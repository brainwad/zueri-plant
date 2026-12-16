# Zürich public plans map

The map shows public plans that are or were on display for public comment
(öffentliche Planauflagen) in the city of Zürich.

*   For each project, each available version of its plans can be selected;
    where available, versions are linked to the city's web page.
*   Multiple projects can be shown at the same time; the order of the shown
    projects can be changed by drag and drop.
*   Projects can be hidden by clicking the "eye" icon.
*   Projects can be filtered by type and by publication date.
*   The archive is complete since 2022; before that, coverage is incomplete.
*   By default all layers of the plans are shown except the legends and the
    traffic-order layers (the traffic-order foreground is switched on when a
    traffic-order project is clicked); layers can be toggled.

Live at https://zueri-plant.pages.dev/.

![The whole city: one box per plan sheet](docs/overview.jpg)

![Zoomed in on project 15020, Sihlhölzlibrücke (plan 4916-72), drawn on top of the neighbouring projects' plans](docs/plan.jpg)

Slippy map of the public street-plan displays (öffentliche Planauflagen) of the
Tiefbauamt Stadt Zürich, current and archived:

*   [Planauflagen nach Stadtkreisen](https://www.stadt-zuerich.ch/de/planen-und-bauen/projekte-und-ausschreibungen/oeffentliche-ausschreibungen-auflage/ausschreibungen-im-strassenraum/oeffentliche-planauflagen/planauflagen-nach-stadtkreisen.html)
*   [Planauflagen-Archiv](https://www.stadt-zuerich.ch/de/planen-und-bauen/projekte-und-ausschreibungen/oeffentliche-ausschreibungen-auflage/ausschreibungen-im-strassenraum/oeffentliche-planauflagen/planauflagen-archiv.html)

The plan PDFs are converted into vector data per layer, georeferenced against
the cadastral survey and drawn with MapLibre GL on the swisstopo light base map.

## Run

Needs python3 with numpy and pycairo, and poppler (`pdftocairo`, `pdftotext`).
Data goes to `~/zurich_plans_data` (outside the source tree).

```shell
python3 -B pipeline/fetch.py       # plan list, PDFs, perimeters of current plans
./pipeline/fetch_ref.sh         # cadastral survey reference data (WFS)
python3 -B pipeline/build.py       # per-PDF extraction + georeferencing, index
python3 serve.py --port 8417    # http://<host>:8417/
```

`build.py` caches per-document results in `~/zurich_plans_data/work/docs`;
re-runs only process new documents (`--force` to redo all, `--only ID,...` for
single planauflagen or documents).

## How it works

*   **Data source**: the iframe app on the city pages reads
    `https://taz.stadt-zuerich.ch/baustellenliste-planauflage/data/*.json`
    (lists, per-planauflage documents); PDFs are under `files/planauflagen/{id}/`.
*   **Layers**: every PDF optional-content group (OCG) is mapped to one of the
    common categories of the TAZ plan standard (01 Titelblatt ... 09
    Anschlussprojekte) by name (`layers.py`). The page is rendered with
    `pdftocairo -svg` once per category with only that category's OCGs on
    (layer state rewritten through an incremental update); the SVG is parsed
    into polygons, polylines and text-glyph outlines, clipped and with dashes
    expanded (`svgparse.py`). PDFs without layers end up in "Plan ohne Ebenen".
*   **Georeferencing** (`georef.py`): the plan's base-data linework is matched
    against land cover, parcels and single objects of the Amtliche Vermessung:
    FFT cross-correlation over all rotations at the title-block scale, a fine
    search, then ICP to the exact edges. Search windows come from the WFS
    perimeters of current plans, the street names in titles and file names, or
    already georeferenced sheets of the same planauflage / project. A sheet is
    accepted when the base linework lies on survey edges with a median residual
    of a few centimetres (wrong matches: about 25 cm, i.e. random) and enough
    of it (15-45 %, depending on the residual) lies within 25 cm of an edge.
    A final affine step absorbs slightly anisotropic exports.
    Search windows also come from addresses in titles and file names.
*   **Projects and versions**: the project number (TAZ Bau-Nr.) is voted from
    all plan documents of a planauflage (incl. profiles): the title-block field
    next to 'Plan-Nr.' and plan numbers count most, then DGN names in the layer
    tree and file names; a number seen only in free text (often an adjacent
    project's label) is not enough. Planauflagen of the same project are its
    versions. Without a number, a planauflage only joins one with (nearly) the
    same title and an overlapping footprint, otherwise it stands alone.
    Projects are listed newest publication first.
*   **Sheet furniture**: full-height vertical lines that separate a title /
    legend column (with no survey linework beyond them), and content far from
    the matched survey linework, are moved to the title layer.
*   **Traffic-order maps** (`vvmap.py`): projects without a georeferenced plan
    (typically Strassenlärmsanierungen) use the 'Geplanter Vollzug' panel of
    their Verkehrsvorschriften PDF: a north-up web-map raster with the measures
    drawn on top as vectors. The raster's edges are matched against the survey
    (scale search with FFT correlation, then ICP); the vectors become the
    'Vordergrund (Verkehrsvorschriften)' layer and the raster image the
    'Hintergrund (Verkehrsvorschriften)' layer.
    Small raster symbols placed on the map (e.g. speed-limit signs) are traced
    into filled polygons, one stacked layer per colour, and added to the
    vectors.
*   **Drittprojekte**: content of the "Anschlussprojekt" layer is split into
    spatial clusters; the project number in each cluster's label is read. A
    fragment is hidden when its project has a georeferenced plan of its own
    (unlabelled fragments: when another project's plan covers it).
*   **Web app** (`web/`): no build step. Plan vectors load per sheet for all
    sheets in view from zoom 15.5, drawn on an 80 % white backdrop.
    Overlapping sheets are stacked by kind of content across all sheets
    (backdrops, base-data fills, project fills, lines, text), so the opaque
    base data of one plan (filled streets and buildings) does not hide another
    plan. Plan files
    are fetched and decoded in MapLibre's worker (`plan://` protocol), not on
    the main thread; sheets out of view stay cached up to 40 MB of plan files
    (uncompressed; `size` per sheet in `index.json`).
    Every project with rendered plan details gets a colour: an outline around
    its sheets and an entry in the 'Angezeigt / Showing' section of the list
    (radio buttons to pick the version if there are several).
    Sheets of other versions that cover substantially different ground (less
    than half of their bbox within the selected version's sheets, e.g. a long
    project published in sections) are shown alongside as footprints; at plan
    zoom as undrawn boxes in the project's colour.
    Each drawn sheet has a tab with its plan number (`planNr` in `index.json`,
    from the title block; else the file name) on its top border, linking to the
    sheet's PDF.
    Measuring tool (ruler button): click points; from the third point on, each
    point lies on the line through the previous two unless Shift is held.
    Measurements stay (in `localStorage`) until selected and deleted (Del /
    Backspace or the delete button).
    Publication date filter: a month track with start/end knobs (calendar
    months, at least one; pushing a knob past the other moves both). Projects
    with a version published in the window are listed, and that version is
    shown by default. Only the current month selected means the last month up
    to today.

## License

The code and documentation in this repository are dedicated to the public
domain under [CC0 1.0](LICENSE). They were written by AI and are probably not
copyrightable anyway; CC0 just removes any doubt.

Not covered by CC0:

- The screenshots in `docs/` show third-party content: the base map
  (© swisstopo) and the cadastral survey and plan drawings (© Stadt Zürich).
- Things the web app loads at runtime, which aren't part of this repository
  and have their own terms: MapLibre GL JS (BSD-3-Clause), the Material
  Symbols font (Google Fonts), swisstopo map tiles and the Stadt Zürich open
  data services (WMS/WFS, Planauflagen).
- The plan PDFs and other data fetched by the pipeline, which also aren't in
  the repository.
