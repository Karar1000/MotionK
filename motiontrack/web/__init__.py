"""Website motion capture: frozen-clock recorder (P6) and analyser (P7)."""
from .analyser import analyse_bundle, score_bundles
from .recorder import record_page, replay_bundle

__all__ = ['record_page', 'replay_bundle', 'analyse_bundle', 'score_bundles']
