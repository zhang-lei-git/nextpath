"""Published cohort structure for class-to-grade position estimation."""
from math import ceil, floor

from pydantic import BaseModel, Field, ValidationError, model_validator

from app.repositories.data_repository import DataRepository

STRUCTURE_FIELD = '初中年级与班型结构'


class ClassGroup(BaseModel):
    name: str = Field(min_length=1)
    standard: str = Field(min_length=1)
    classes: int = Field(gt=0)
    class_size_min: int = Field(gt=0)
    class_size_max: int = Field(gt=0)
    ahead_share: tuple[float, float] | None = None

    @model_validator(mode='after')
    def valid_ranges(self):
        if self.class_size_min > self.class_size_max:
            raise ValueError('班额区间顺序错误')
        if self.ahead_share is not None and not 0 <= self.ahead_share[0] <= self.ahead_share[1] <= 1:
            raise ValueError('排在参考位置前的人数比例须为 0 至 1 的区间')
        return self


class CohortStructure(BaseModel):
    cohort_year: int = Field(ge=2020, le=2100)
    campus: str = Field(min_length=1)
    grade_size: int = Field(gt=0)
    groups: list[ClassGroup] = Field(min_length=1)

    @model_validator(mode='after')
    def reconcile_enrollment(self):
        low = sum(group.classes * group.class_size_min for group in self.groups)
        high = sum(group.classes * group.class_size_max for group in self.groups)
        if not low <= self.grade_size <= high:
            raise ValueError('年级人数须与各班型的班数和班额相符')
        return self


async def school_position(session, profile, exam):
    if not profile.junior_school or exam.comparison_mode != 'standard':
        return None
    if exam.grade_rank and exam.grade_size:
        return None
    facts = await DataRepository(session).published_school_facts(profile.city, profile.cohort_year, profile.junior_school)
    eligible = [fact for fact in facts if fact.field == STRUCTURE_FIELD and fact.evidence_ids
                and fact.value.get('cohort_year') == profile.cohort_year and fact.confidence in ('official', 'verified')]
    if len(eligible) != 1:
        return None
    try:
        structure = CohortStructure.model_validate(eligible[0].value)
    except ValidationError:
        return None
    size = structure.grade_size
    if exam.grade_rank:
        if exam.participant_scope != '年级' or exam.grade_rank > size:
            return None
        return dict(method='reported_rank_known_cohort', rank_range=[exam.grade_rank, exam.grade_rank],
                    grade_size=size, fact_id=eligible[0].id, campus=structure.campus)
    if not exam.class_rank or profile.class_type_standard in (None, '', '未知'):
        return None
    same = [group for group in structure.groups if group.standard == profile.class_type_standard]
    if len(same) != 1 or exam.class_rank > same[0].class_size_max:
        return None
    group = same[0]
    # Start with the recorded rank; approximate peers only in comparable classes.
    lower = upper = exam.class_rank
    peer_percentile = (exam.class_rank - 1) / group.class_size_max, (exam.class_rank - 1) / group.class_size_min
    for other in structure.groups:
        if other is group:
            count = other.classes - 1
            share = max(0, peer_percentile[0] - .12), min(1, peer_percentile[1] + .12)
        else:
            count = other.classes
            share = other.ahead_share or (0, 1)
        lower += floor(count * other.class_size_min * share[0])
        upper += ceil(count * other.class_size_max * share[1])
    return dict(method='estimated_from_class', rank_range=[min(size, lower), min(size, upper)],
                grade_size=size, fact_id=eligible[0].id, campus=structure.campus)
