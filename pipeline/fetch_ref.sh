#!/bin/sh
# Downloads the cadastral survey reference layers (Amtliche Vermessung Stadt Zürich, WFS, LV95).
set -e
DATA="${1:-$HOME/zurich_plans_data}"
mkdir -p "$DATA/ref"
cd "$DATA/ref"
B='https://www.ogd.stadt-zuerich.ch/wfs/geoportal/Amtliche_Vermessung_Stadt_Zuerich?SERVICE=WFS&REQUEST=GetFeature&VERSION=1.1.0&OUTPUTFORMAT=application/json&SRSNAME=EPSG:2056'
for pair in boflaeche:av_bo_boflaeche_a liegenschaft:av_li_liegenschaft_a \
    ei_flaeche:av_ei_flaechenelement_a ei_linie:av_ei_linienelement \
    strassenstueck:av_geb_strassenstueck lokname:av_geb_lokalisationsname \
    strnamen_t:av_geb_strassennamen_t adressen:av_geb_gebaeudeadresse_t; do
  f="${pair%%:*}"
  t="${pair#*:}"
  curl -sSL "$B&TYPENAME=$t" -o "$f.json"
  echo "$f.json $(wc -c < "$f.json") bytes"
done
rm -f "$DATA/work/ref_cache.pkl"
