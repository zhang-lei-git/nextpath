"""Compare existing and candidate projections against separately verified family outcomes."""
import argparse
import asyncio
from datetime import date
import json
from pathlib import Path
from statistics import mean, median
import sys

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.database import SessionLocal
from app.domain.models import AnalysisModelVersion
from app.services.family_outcome_service import FamilyOutcomeService
from app.services.model_evaluation_service import ModelEvaluationService


def update(rows, truth, before, after, minimum=0):
    if truth is None or not (before and after):
        return
    if any(len(band) != 2 or not minimum <= band[0] <= band[1] for band in (before, after)):
        return
    rows.append((truth, before, after))


def metrics(rows):
    result = {'comparable': len(rows)}
    if not rows:
        return result
    for index, label in ((1, 'baseline'), (2, 'candidate')):
        errors = [abs(sum(row[index]) / 2 - row[0]) for row in rows]
        result[label] = {'mae': round(mean(errors), 3), 'median_absolute_error': round(median(errors), 3),
                         'interval_covered': sum(row[index][0] <= row[0] <= row[index][1] for row in rows),
                         'average_interval_width': round(mean(row[index][1] - row[index][0] for row in rows), 3)}
    return result


async def evaluate(year, model_id, exam_start=None):
    async with SessionLocal() as session:
        cases, ignored = await FamilyOutcomeService(session).evaluation_cases(year, exam_start)
        if model_id and not await session.get(AnalysisModelVersion, model_id):
            raise ValueError('未找到指定的候选模型')
        scores, ranks = [], []
        ignored['replay_unavailable_or_changed'] = 0
        if model_id:
            service = ModelEvaluationService(session)
            for sample, run_id in cases:
                try:
                    compared = await service.compare(model_id, run_id)
                except HTTPException:
                    ignored['replay_unavailable_or_changed'] += 1
                    continue
                if not compared['persisted_forecast_matches']:
                    ignored['replay_unavailable_or_changed'] += 1
                    continue
                projection = next(row for row in compared['rows'] if row['scenario'] == 'reasonable_projection')
                before, after = projection['before'] or {}, projection['after'] or {}
                update(scores, sample.final_total_score, before.get('total_range'), after.get('total_range'))
                if sample.final_candidate_count:
                    update(ranks, sample.final_city_rank, before.get('estimated_rank_range'), after.get('estimated_rank_range'), minimum=1)
        return {'cohort_year': year, 'candidate': model_id, 'eligible_pre_exam_replays': len(cases),
                'excluded': ignored, 'score': metrics(scores), 'rank': metrics(ranks),
                'status': 'diagnostic' if scores or ranks else 'insufficient_evidence_or_candidate',
                'scope': '仅纳入经授权、已核验且保存考前预测的同人配对。候选须在查看留出结果前冻结，结果用于评估。'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--year', type=int, required=True, choices=range(2025, 2101), metavar='YEAR')
    parser.add_argument('--candidate')
    parser.add_argument('--exam-start', type=date.fromisoformat, help='Official examination start date for the evaluated cohort')
    args = parser.parse_args()
    if args.exam_start and (args.exam_start.year != args.year or not 5 <= args.exam_start.month <= 7):
        parser.error('--exam-start must be in May to July of the evaluated cohort')
    print(json.dumps(asyncio.run(evaluate(args.year, args.candidate, args.exam_start)), ensure_ascii=False, indent=2))
