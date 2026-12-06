"""One BLAS thread before numpy loads: the models solve many small systems, which a multi-threaded BLAS
makes slower, not faster (see src/costfc/handler.py)."""
import os

for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")
