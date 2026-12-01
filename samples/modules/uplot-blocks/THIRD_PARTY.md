# Third-party software in this module

For legal review before distribution. One dependency, bundled unmodified.

| | |
|---|---|
| **Name** | uPlot |
| **Version** | 1.6.32 (pinned) |
| **License** | MIT — © 2022 Leon Sorokin |
| **Source** | <https://github.com/leeoniya/uPlot> |
| **Obtained from** | `https://registry.npmjs.org/uplot/-/uplot-1.6.32.tgz` on 2026-11-17 |
| **Package integrity** | `sha512-KIMVnG68zvu5XXUbC4LQEPnhwOxBuLyW1AHtpm6IKTXImkbLgkMy+jabjLgSLMasNuGGzQm/ep3tOkyTxpiQIw==` — matches the value the npm registry publishes for this version |
| **Used by** | `blocks/timeseries` |
| **Modifications** | None. Two files copied from the package's `dist/`, plus its `LICENSE`. |

| File in this module | From the package | SHA-256 |
|---|---|---|
| `blocks/timeseries/assets/uPlot.iife.min.js` | `dist/uPlot.iife.min.js` | `19c8d4c6ad88929a79f4ae49d6f7161566dfd0ba3d15cc495e974f787eb78f1f` |
| `blocks/timeseries/assets/uPlot.min.css` | `dist/uPlot.min.css` | `df630c6a8d6f8eeaff264b50f73ce5b114f646ffd9a0bb74f049b0a00135fa04` |
| `blocks/timeseries/licenses/uPlot-LICENSE.txt` | `LICENSE` | `8f989229699b4fe2f1a0432d0e9edc338a8a911e250e2d1b01ecd770a5f5b1bd` |

**Redistribution.** The MIT license permits redistribution, including in minified form, provided
the copyright notice and permission notice accompany it. They do: `licenses/uPlot-LICENSE.txt`
is part of the block package, is installed with it to
`s3://<system bucket>/external-blocks/uplot_blocks/timeseries/<version>/licenses/`, and the
registry row records its key (`third_party[].notice_key`). The minified script also keeps its
own header comment (`/*! https://github.com/leeoniya/uPlot (v1.6.32) */`).

**Runtime dependencies of uPlot:** none.

**Everything else in this module** (`renderer.html`, `options.schema.json`, `block.json`,
`module.json`, `tofu/`, the synthetic `sample/wells.csv`) is original work.

The same inventory is machine-readable in `blocks/timeseries/block.json` (`third_party`), which
`stratactl blocks validate` checks: every bundled library must be listed with its version,
license and a notice file that is in the package.
