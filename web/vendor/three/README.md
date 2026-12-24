# three.js 0.185.1 (vendored)

MIT, see `LICENSE`. Six ES modules, 832,794 bytes (209 KB gzipped), loaded only by `web/foreman3d.js`. Why vendored and not a CDN: `docs/FRONTEND.md`, section "3D foreman".

0.185 is the last line whose npm package ships `*.min.js` builds; from 0.186 on they would have to be minified here.

| file | from the npm package | change |
|---|---|---|
| `three.module.min.js`, `three.core.min.js` | `build/` | none |
| `GLTFLoader`, `OrbitControls`, `BufferGeometryUtils`, `SkeletonUtils` (`.min.js`) | `examples/jsm/` | minified one by one (not bundled), import paths rewritten |

`BufferGeometryUtils` and `SkeletonUtils` are here only because GLTFLoader imports them. The paths are rewritten because a bare `"three"` import needs an inline import map, which the `robocoder serve` CSP blocks.

To rebuild, in an empty directory:

```
npm pack three@0.185.1    # sha512-5aojFCXKwnjBRZvUnt3WFfEcvUJgkN5LlijRFN95hMy8WVkG4I0QNcJE+OuWvuJ0bOdStrbfXn0pkd6/QyiAlg==
tar xzf three-0.185.1.tgz
for f in loaders/GLTFLoader controls/OrbitControls utils/BufferGeometryUtils utils/SkeletonUtils; do
  npx esbuild@0.28.2 package/examples/jsm/$f.js --minify --legal-comments=inline --format=esm |
    sed -E 's#from"three"#from"./three.module.min.js"#g; s#from"\.\./utils/([A-Za-z]+)\.js"#from"./\1.min.js"#g' > $(basename $f).min.js
done
```

`tests/test_foreman3d_site.py` pins the SHA-256 of every file.
