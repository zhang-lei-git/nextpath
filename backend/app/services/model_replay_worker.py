"""Private subprocess entrypoint; loads only hash-verified locally captured source."""
import json
import sys
import types
from datetime import date
from pathlib import Path

sys.path.insert(0,str(Path(__file__).parents[2]))
sources = json.loads(Path(sys.argv[1]).read_text())
context = json.load(sys.stdin)
package = '_nextpath_replay'
sys.modules[package] = types.ModuleType(package)
order = ('schemas','position_engine','published_reference_data','annual_distribution','position_fusion','school_boundary','scoring_scheme','junior_school_tier_prior','commuter_zone','prediction')
active_order = tuple(name for name in order if name + '.py' in sources)
for name in active_order:
    module = types.ModuleType(f'{package}.{name}')
    module.__file__ = name + '.py'
    sys.modules[module.__name__] = module
    source = sources[name+'.py'].replace('from app.domain.schemas import',f'from {package}.schemas import')
    for dependency in active_order:
        source = source.replace(f'from app.services.{dependency} import', f'from {package}.{dependency} import')
    exec(compile(source,module.__file__,'exec'),module.__dict__)
modules = {name:sys.modules[f'{package}.{name}'] for name in active_order}
scoring = modules['scoring_scheme']
schemes = {}
for item in context['schemes']:
    item = dict(item); region=item.pop('region');item['published_on']=date.fromisoformat(item['published_on'])
    schemes[(region,item['year'])]=scoring.ScoringScheme(**item)
scoring._scheme_overrides.set(schemes)
reference=context['reference']
if reference:
    reference=dict(reference)
    reference['school_references']=tuple(modules['published_reference_data'].PublishedSchoolReference(**row) for row in reference['school_references'])
    reference['rank_points']=tuple(tuple(point) for point in reference['rank_points'])
    reference=modules['published_reference_data'].PublishedReferenceData(**reference)
inputs=dict(context['inputs'])
if inputs.get('analysis_date'): inputs['analysis_date']=date.fromisoformat(inputs['analysis_date'])
if isinstance(inputs.get('preferred_zones'), list): inputs['preferred_zones']=tuple(inputs['preferred_zones'])
allowed_input_fields = getattr(modules['prediction'].PredictionInput, '__dataclass_fields__', None)
if allowed_input_fields is not None:
    inputs = {k: v for k, v in inputs.items() if k in allowed_input_fields}
inputs=modules['prediction'].PredictionInput(**inputs)
engine=modules['prediction'].BaselinePredictionEngine(reference,
    model_version=context.get('model_version'),annual_distribution_version=context.get('annual_version'),school_boundary_version=context.get('boundary_version'),
    position_parameters=context['position_parameters'],annual_distribution_parameters=context['annual_parameters'],
    school_boundary_parameters=context['boundary_parameters'],
    calibration_points=tuple(modules['position_engine'].CalibrationPoint(**p) for p in context['calibration_points']))
print(json.dumps(engine.predict(inputs).model_dump(mode='json'),ensure_ascii=False))
