# Brand icon sources

`icon.svg` and `dark_icon.svg` are the sources for the PNGs in
`custom_components/apc_rackpdu/brand/`, which Home Assistant (2026.3+) and HACS
use for the integration's icon. It's an original design (outlet faceplate with
a power badge), not APC's or Schneider Electric's logo.

Regenerate after editing:

```bash
for n in icon dark_icon; do
  rsvg-convert -w 256 -h 256 assets/brand/$n.svg -o custom_components/apc_rackpdu/brand/$n.png
  rsvg-convert -w 512 -h 512 assets/brand/$n.svg -o "custom_components/apc_rackpdu/brand/$n@2x.png"
done
```
