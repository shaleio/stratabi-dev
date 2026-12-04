# Example module: Vibration Lab, big results, async tiles, an extension and the native resampler

A StrataBI module with **synthetic data only**: one accelerometer on a gearbox shaft with a
rolling-element bearing, 51.2 kHz for 1,000 s = **51.2 million samples** through a run-up, steady
run and coast-down, with five machine conditions (healthy, outer-race fault, inner-race fault,
imbalance, misalignment). Module id `vibration_lab`.

What it shows:

- **Async Lambda tiles and a shared cache.** The first tile to run for a (condition, speed) generates
  the run in one pass and caches it in S3 under a conditional-put lock; the other tiles wait for it.
- **A big prefix result.** The raw waveform is written as Parquet parts plus `_manifest.json`
  (`exec.result_layout: "prefix"`), read back column by column.
- **A custom-block extension with `downsample`.** The waveform tile uses the uPlot block from
  `samples/modules/uplot-blocks/` (`raw_html` `config.extension`), with
  `"downsample": {"x": "t", "y": ["a"], "max_points": 40000}` so the browser gets 40,000 points.
- **The native resampler.** `waveform_slice` is a `plotly_resampler` tile: zoom to re-resample.
- **The signal analysis.** Welch spectrum, envelope spectrum (band-pass 4.8-8 kHz, Hilbert), a
  spectrogram, RMS velocity against ISO 10816 zones, kurtosis. The bearing geometry (6205-like:
  BPFO 3.585x, BPFI 5.415x, BSF 2.356x, FTF 0.398x shaft speed) is in `src/vib/model.py`.

```
src/vib/model.py       the signal model and the analysis
src/vib/handler.py     one Lambda: every tile, the cache, the prefix writer
build.py               writes module.json and local-pages/vibration_lab.json
run_local.py           runs every tile on an in-memory S3 (moto) and renders it
tofu/, stratabi-module.json, install.schema.json, scripts/build.sh   packaging for an AWS install
llm_context.txt        how a dashboard or agent uses the module
```

## Run it locally (no AWS)

The default local size is **4 chunks = 4.1 million samples** (a few seconds). `VIB_CHUNKS=50` is
the full 51.2 million (several hundred MB of Parquet in the mock, minutes; measure memory before trying it).

```bash
pip install "moto[server]>=5"          # from the repository root, with the venv active
cd samples/modules/vibration-lab
python run_local.py --check                       # 4.1 M samples
VIB_CHUNKS=24 python run_local.py --check         # 24.6 M samples
python run_local.py --check --condition inner --speed 2400
```

It runs each tile's Lambda as a sync call on moto, checks the manifest and reads the prefix back with
pyarrow, then renders the stand-in page. A shorter run squeezes the same profile (run-up, steady,
coast-down) into fewer chunks, so the shapes match but spectral detail is coarser.

Limits: the stand-in page does not draw the uPlot tile (a custom block renders once it is registered; `engine-health/run_local.py --app`
shows how to register one against the mock, which this example does not do), inputs do not re-run tiles, and in AWS the tiles run
async while `run_local.py` calls them sync.

## Deploy with OpenTofu (your own AWS account)

As in `../engine-health/README.md`: `bash scripts/build.sh`, then `tofu init`, `plan` and `apply` in
`tofu/` against a Developer Edition data plane (`name_prefix`, `pandas_layer_arn` and the other
variables are documented in `tofu/variables.tf`); install `uplot_blocks` first (`../uplot-blocks/`), and the Lambda's `memory_mb` defaults to 3,008 for the full run (your account may cap it). Offline checks: `tofu init -backend=false && tofu validate && tofu test`.
Confirm the AWS account first; this creates billable resources.
