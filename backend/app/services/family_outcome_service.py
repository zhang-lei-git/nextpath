from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert

from app.domain.models import AnalysisRun, ConsentRecord, DataEvidence, Exam, OutcomeSample, StudentProfile
from app.services.analysis_model_service import AnalysisModelService
from app.services.scoring_scheme import bind_published_scheme, scoring_scheme_for_region


PURPOSE = 'family_outcome_calibration_v1'
BEIJING = timezone(timedelta(hours=8))
EXAM_START = {2025: date(2025, 6, 21), 2026: date(2026, 6, 20)}


class OutcomeSubmission(BaseModel):
    exam_id: str = Field(min_length=1, max_length=36)
    final_total_score: float = Field(ge=0, le=1000, allow_inf_nan=False)
    final_city_rank: int | None = Field(default=None, ge=1, le=1_000_000)
    final_candidate_count: int | None = Field(default=None, ge=1, le=1_000_000)
    consent: Literal[True]

    model_config = {'extra': 'forbid'}

    @model_validator(mode='after')
    def check_rank(self):
        if self.final_candidate_count is not None and (
            self.final_city_rank is None or self.final_city_rank > self.final_candidate_count
        ):
            raise ValueError('请核对城六区排名和参考人数')
        return self


class OutcomeReview(BaseModel):
    decision: Literal['approved', 'rejected']
    submitted_at: datetime
    note: str = Field(min_length=1, max_length=1000)
    evidence_id: str | None = Field(default=None, max_length=36)

    @model_validator(mode='after')
    def check_note(self):
        self.note = self.note.strip()
        if not self.note:
            raise ValueError('请填写核验说明')
        return self


class FamilyOutcomeService:
    def __init__(self, session):
        self.session = session

    async def profile(self, owner_id):
        return await self.session.scalar(select(StudentProfile).where(StudentProfile.owner_id == owner_id))

    @staticmethod
    def consent_key(profile):
        return str(uuid5(NAMESPACE_URL, f'nextpath:{PURPOSE}:{profile.id}'))

    @staticmethod
    def mock_total(exam):
        return exam.total_score if exam.score_includes_pe else exam.total_score + exam.physical_score

    async def eligible_exams(self, profile):
        if not profile or not profile.junior_school or profile.admission_region != '西安城六区':
            return None, []
        year = profile.cohort_year
        if datetime.now(BEIJING).date() < date(year, 7, 1):
            return None, []
        await bind_published_scheme(self.session, profile.admission_region, year)
        scheme = scoring_scheme_for_region(profile.admission_region, year)
        if not scheme:
            return None, []
        exams = await self.session.scalars(select(Exam).where(
            Exam.profile_id == profile.id,
            Exam.exam_date >= date(year - 1, 9, 1), Exam.exam_date < EXAM_START.get(year, date(year, 7, 1)),
            Exam.comparison_mode == 'standard', Exam.total_full_mark == scheme.total_full_mark,
        ).order_by(Exam.exam_date.desc(), Exam.created_at.desc()))
        eligible = [exam for exam in exams if AnalysisModelService.assessment_stage(exam.name) in ('一模', '二模', '三模')
                    and (exam.score_includes_pe or exam.physical_score is not None)
                    and 0 <= self.mock_total(exam) <= scheme.total_full_mark]
        return scheme, eligible

    async def family_view(self, owner_id, *, include_options=True):
        profile = await self.profile(owner_id)
        sample = await self.session.get(OutcomeSample, self.consent_key(profile)) if profile else None
        result = {'submission': None}
        if sample:
            result['submission'] = {key: getattr(sample, key) for key in (
                'exam_id', 'cohort_year', 'final_total_score', 'final_full_mark', 'final_city_rank', 'final_candidate_count', 'status',
            )}
        if include_options:
            scheme, exams = await self.eligible_exams(profile)
            result.update(cohort_year=profile.cohort_year if profile else None,
                          final_full_mark=scheme.total_full_mark if scheme else None,
                          exams=[{'id': exam.id, 'stage': AnalysisModelService.assessment_stage(exam.name),
                                  'date': exam.exam_date, 'total_score': self.mock_total(exam)} for exam in exams])
        return result

    async def submit(self, owner_id, payload):
        profile = await self.profile(owner_id)
        scheme, exams = await self.eligible_exams(profile)
        exam = next((item for item in exams if item.id == payload.exam_id), None)
        if not exam:
            raise HTTPException(422, '请选择本届已保存且计分口径一致的模拟考试')
        if payload.final_total_score > scheme.total_full_mark:
            raise HTTPException(422, '中考总分不能超过本届满分')
        consent_key = self.consent_key(profile)
        now = datetime.now(timezone.utc)
        consent = insert(ConsentRecord).values(id=consent_key, owner_id=owner_id, profile_id=profile.id,
                                               purpose=PURPOSE, status='granted', granted_at=now)
        await self.session.execute(consent.on_conflict_do_update(index_elements=['id'], set_={
            'status': 'granted', 'granted_at': now, 'revoked_at': None,
        }, where=ConsentRecord.status != 'granted'))
        grade_scope = exam.participant_scope in (None, '', '年级') and exam.grade_rank and exam.grade_size
        values = dict(exam_id=exam.id, region=profile.admission_region, junior_school=profile.junior_school,
                      class_type_standard=profile.class_type_standard, cohort_year=profile.cohort_year,
                      assessment_stage=AnalysisModelService.assessment_stage(exam.name), assessment_date=exam.exam_date,
                      mock_total_score=self.mock_total(exam), mock_full_mark=exam.total_full_mark,
                      grade_rank=exam.grade_rank if grade_scope else None, grade_size=exam.grade_size if grade_scope else None,
                      final_total_score=payload.final_total_score, final_full_mark=scheme.total_full_mark,
                      final_city_rank=payload.final_city_rank, final_candidate_count=payload.final_candidate_count)
        sample = insert(OutcomeSample).values(id=consent_key, anonymous_student_id=consent_key, consent_id=consent_key,
                                             status='pending_review', created_at=now, evidence_ids=[], **values)
        changed = [getattr(OutcomeSample, key).is_distinct_from(value) for key, value in values.items()]
        await self.session.execute(sample.on_conflict_do_update(index_elements=['id'], set_={
            **values, 'status': 'pending_review', 'evidence_ids': [], 'review_note': None, 'created_at': now,
        }, where=or_(*changed)))
        await self.session.commit()
        return await self.family_view(owner_id, include_options=False)

    async def revoke(self, owner_id):
        consents = select(ConsentRecord.id).where(ConsentRecord.owner_id == owner_id, ConsentRecord.purpose == PURPOSE)
        await self.session.execute(delete(OutcomeSample).where(OutcomeSample.consent_id.in_(consents)))
        await self.session.execute(delete(ConsentRecord).where(ConsentRecord.owner_id == owner_id, ConsentRecord.purpose == PURPOSE))
        await self.session.commit()

    async def export(self, owner_id):
        return [self.summary(sample) for sample in await self.session.scalars(self.granted().where(ConsentRecord.owner_id == owner_id))]

    @staticmethod
    def summary(sample):
        return {key: getattr(sample, key) for key in (
            'region', 'junior_school', 'class_type_standard', 'cohort_year', 'assessment_stage', 'assessment_date',
            'mock_total_score', 'mock_full_mark', 'grade_rank', 'grade_size', 'final_total_score', 'final_full_mark',
            'final_city_rank', 'final_candidate_count', 'status', 'created_at',
        )}

    @staticmethod
    def granted():
        return select(OutcomeSample).join(ConsentRecord, OutcomeSample.consent_id == ConsentRecord.id).where(
            ConsentRecord.purpose == PURPOSE, ConsentRecord.status == 'granted',
        )

    async def review_page(self, page, year, status):
        query = self.granted()
        if status:
            query = query.where(OutcomeSample.status == status)
        if year is not None:
            query = query.where(OutcomeSample.cohort_year == year)
        total = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        records = await self.session.scalars(query.order_by(OutcomeSample.created_at.desc(), OutcomeSample.id.desc())
                                             .offset((page - 1) * 20).limit(20))
        return {'items': [{**self.summary(sample), 'id': sample.id, 'review_note': sample.review_note,
                           'evidence_ids': sample.evidence_ids} for sample in records],
                'total': total, 'page': page, 'page_size': 20}

    async def review(self, identity, payload):
        evidence_id = payload.evidence_id if payload.decision == 'approved' else None
        if payload.decision == 'approved' and (not evidence_id or not await self.session.get(DataEvidence, evidence_id)):
            raise HTTPException(422, '请关联已核对的脱敏原件')
        submitted_at = payload.submitted_at
        if submitted_at.tzinfo:
            submitted_at = submitted_at.astimezone(timezone.utc).replace(tzinfo=None)
        granted_ids = select(ConsentRecord.id).where(ConsentRecord.purpose == PURPOSE, ConsentRecord.status == 'granted')
        outcome = await self.session.execute(update(OutcomeSample).where(
            OutcomeSample.id == identity, OutcomeSample.consent_id.in_(granted_ids),
            OutcomeSample.status == 'pending_review', OutcomeSample.created_at == submitted_at,
        ).values(status=payload.decision, review_note=payload.note, evidence_ids=[evidence_id] if evidence_id else []))
        if not outcome.rowcount:
            raise HTTPException(409, '这条回填已变更，请刷新后核对')
        await self.session.commit()
        return {'ok': True}

    async def evaluation_cases(self, year, exam_start=None):
        cutoff = datetime.combine(exam_start or EXAM_START.get(year, date(year, 6, 1)), datetime.min.time(), BEIJING)
        cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
        outcomes = (await self.session.execute(self.granted().add_columns(ConsentRecord.profile_id).where(
            OutcomeSample.status == 'approved', OutcomeSample.cohort_year == year,
        ))).all()
        ignored = {'no_pre_exam_forecast': 0, 'missing_replay_artifact': 0, 'evidence_removed': 0}
        cases = []
        for sample, profile_id in outcomes:
            if not sample.assessment_date or not sample.evidence_ids or not await self.session.get(DataEvidence, sample.evidence_ids[0]):
                ignored['evidence_removed'] += 1
                continue
            rows = await self.session.scalars(select(AnalysisRun).where(
                AnalysisRun.profile_id == profile_id, AnalysisRun.exam_id == sample.exam_id,
                AnalysisRun.status == 'completed', AnalysisRun.run_at < cutoff, AnalysisRun.data_cutoff_at < cutoff,
            ).order_by(AnalysisRun.run_at.desc(), AnalysisRun.id.desc()))
            has_saved_input = False
            for run in rows:
                snapshot = run.input_snapshot
                context = snapshot.get('replay_context') or {}
                inputs = context.get('inputs', {})
                if (inputs.get('analysis_year') != year or inputs.get('total_full_mark') != sample.mock_full_mark
                    or inputs.get('admission_region') != sample.region or inputs.get('assessment_stage') != sample.assessment_stage
                    or inputs.get('analysis_date') != sample.assessment_date.isoformat()):
                    continue
                actual_mock = inputs.get('total_score')
                if actual_mock is None:
                    continue
                if not inputs.get('score_includes_pe', True):
                    physical = inputs.get('physical_score')
                    if physical is None:
                        continue
                    actual_mock += physical
                if abs(actual_mock - sample.mock_total_score) > 1e-6:
                    continue
                has_saved_input = True
                if snapshot.get('artifact_id'):
                    cases.append((sample, run.id))
                    break
            else:
                ignored['missing_replay_artifact' if has_saved_input else 'no_pre_exam_forecast'] += 1
        return cases, ignored
