"""The clinical-labs example module's own tests (samples/modules/clinical-labs/tests), run with the Dev suite."""
import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_MOD = ROOT / "samples" / "modules" / "clinical-labs"
sys.path.insert(0, str(_MOD / "src" / "labs"))
_spec = importlib.util.spec_from_file_location("clinical_labs_module_tests", _MOD / "tests" / "test_clinical_labs.py")
_tests = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_tests)
globals().update({k: v for k, v in vars(_tests).items() if k.startswith("test_") or k in ("world", "full", "pv")})
