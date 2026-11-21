from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]

def load(path=None):
    config = yaml.safe_load(Path(path or ROOT / 'config.yaml').read_text())
    if config.get('jobright_mode', 'github_only') not in ('github_only', 'pages_ok'):
        raise ValueError('Invalid jobright_mode')
    return config
