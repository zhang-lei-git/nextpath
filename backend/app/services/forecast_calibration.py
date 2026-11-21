"""Separate score development evidence from local-to-regional rank evidence."""
from statistics import median


def score_profile(samples, minimum_samples=15):
    pairs=[];groups=set()
    for sample in samples:
        # Only comparable, explicitly normalized totals support score calibration.
        if sample.get('mock_total_score') is None or sample.get('final_total_score') is None: continue
        full=sample.get('mock_full_mark')
        if not full or full != sample.get('final_full_mark'): continue
        group=sample.get('anonymous_group') or sample.get('id')
        if group and group in groups:continue
        if group:groups.add(group)
        pairs.append(sample['final_total_score']-sample['mock_total_score'])
    if len(pairs)<minimum_samples:return None
    center=median(pairs)
    residual=median(abs(value-center) for value in pairs)
    return {'sample_count':len(pairs),'score_gain':center,'residual_points':max(3.0,residual),
        'method':'reviewed_paired_score_median'}
