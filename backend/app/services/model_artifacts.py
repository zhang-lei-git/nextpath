"""Immutable source artifacts for isolated replay; never accepts uploaded code."""
import hashlib
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from app.core.config import settings

FILES = ('position_engine.py','published_reference_data.py','annual_distribution.py','forecast_calibration.py',
         'position_fusion.py','school_boundary.py','scoring_scheme.py','junior_school_tier_prior.py','commuter_zone.py','prediction.py')


def capture_artifact():
    directory = Path(__file__).parent
    sources = {name:(directory / name).read_text() for name in FILES}
    sources['schemas.py'] = (directory.parent / 'domain/schemas.py').read_text()
    body = json.dumps(sources, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(body.encode()).hexdigest()
    root = settings.upload_dir / 'model-artifacts'
    root.mkdir(parents=True, exist_ok=True)
    path = root / f'{digest}.json'
    if not path.exists():
        try:
            with path.open('x') as stream:
                stream.write(body)
        except FileExistsError:
            pass
    return digest


def replay(artifact_id, context):
    if not isinstance(artifact_id,str) or len(artifact_id)!=64 or any(c not in '0123456789abcdef' for c in artifact_id):
        raise ValueError('无效模型制品标识')
    path = settings.upload_dir / 'model-artifacts' / f'{artifact_id}.json'
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != artifact_id:
        raise ValueError('模型制品校验失败')
    result = subprocess.run([sys.executable, str(Path(__file__).with_name('model_replay_worker.py')), str(path)],
        input=json.dumps(context,ensure_ascii=False),text=True,capture_output=True,timeout=20,
        cwd=str(Path(__file__).parents[2]))
    if result.returncode:
        raise ValueError('模型重放失败，请检查制品和契约兼容性')
    return json.loads(result.stdout)


def replay_context(reference, inputs, predictor, calibration_points):
    values = asdict(inputs)
    values['analysis_date'] = inputs.analysis_date.isoformat() if inputs.analysis_date else None
    from app.services.scoring_scheme import SCORING_SCHEMES, _scheme_overrides
    schemes = {**{('西安城六区',year):scheme for year,scheme in SCORING_SCHEMES.items()}, **_scheme_overrides.get()}
    return dict(reference=asdict(reference) if reference else None, inputs=values,
        position_parameters=predictor.position_parameters,
        model_version=predictor.version,annual_version=predictor.annual_distribution.version,boundary_version=predictor.school_boundary_version,
        annual_parameters=predictor.annual_distribution.parameters,
        boundary_parameters=predictor.school_boundary.parameters,
        calibration_points=[asdict(p) for p in calibration_points],
        schemes=[dict(region=region,**{**asdict(scheme),'published_on':scheme.published_on.isoformat()}) for (region,year),scheme in schemes.items()])
