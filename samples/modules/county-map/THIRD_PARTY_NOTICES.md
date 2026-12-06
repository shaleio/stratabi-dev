# Third-party notices

The map bundles d3-geo (3.1.2), d3-array (3.2.5), topojson-client (3.1.0) and the us-atlas county shapes
(3.0.1), vendored unchanged in `app-src/vendor/` and compiled into `blocks/county_app/county.js` by
`build_app.sh`. All four are ISC licensed (d3-geo also carries an MIT notice for GeographicLib-derived code);
the licences are in `app-src/vendor/LICENSE-*` and, so that they ship with the app, in
`blocks/county_app/licenses/`, each named by a `third_party` entry in `blocks/county_app/block.json`.

us-atlas is a redistribution of the US Census Bureau's cartographic boundary files (2017 edition), which are
works of the US government and carry no copyright. Nothing else is bundled: no basemap, no tiles, no fonts.
