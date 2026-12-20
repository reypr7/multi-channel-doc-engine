# Geo & Motion Libraries (`assets/geo/`)

Third-party map datasets and minified JavaScript bundles are intentionally **excluded** from Git history.
To enable dynamic SVG/D3/TopoJSON maps locally, download the open-license assets below into `assets/geo/` (or point `GEO_ASSETS_DIR` in `.env` to a local folder).

## Required Open-License Files

| Filename | Source / Package | License |
| --- | --- | --- |
| `countries-50m.json` | `world-atlas` (Natural Earth 50m TopoJSON) | ISC / Public Domain |
| `world-110m.json` | `world-atlas` (Natural Earth 110m TopoJSON) | ISC / Public Domain |
| `d3-array.min.js` | `d3-array` | ISC |
| `d3-geo.min.js` | `d3-geo` | ISC |
| `topojson-client.min.js` | `topojson-client` | ISC |
| `gsap.min.js` | `gsap` (optional; verify license for your use case) | Standard "No Charge" / check terms |

## Quick Fetch Example (Node / npm)

```bash
npm init -y
npm install world-atlas d3-array d3-geo topojson-client
cp node_modules/world-atlas/countries-50m.json assets/geo/
cp node_modules/world-atlas/countries-110m.json assets/geo/
cp node_modules/d3-array/dist/d3-array.min.js assets/geo/
cp node_modules/d3-geo/dist/d3-geo.min.js assets/geo/
cp node_modules/topojson-client/dist/topojson-client.min.js assets/geo/
```

## Optional Regional Overrides

If you need subnational boundaries for a specific country, drop an open-license GeoJSON file at `assets/geo/region_override.geojson` and reference it under `map_policy.tiers.subnational_optional` in your `config/local_lock_spec.json`.

When geo files are absent, the template renderer falls back cleanly to editorial data cards without crashing the episode build.
