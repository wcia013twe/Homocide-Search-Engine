"""County map geometry from Census 2021 1:20 million cartographic boundaries."""
import json
import math
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile
from research_app.jurisdiction import counties


def boundaries(state_code):
    """Return fresh features for a layer to annotate without mutating shared state."""
    # Databricks Apps snapshots can omit ZIP archives. Ship the same per-state
    # JSON entries as ordinary workspace files in the deployed package.
    packaged = Path(__file__).with_name("county_geometry") / (state_code + ".json")
    if len(state_code) != 2 or not state_code.isalpha():
        raise ValueError("Expected a two-letter state code.")
    if packaged.is_file():
        features = json.loads(packaged.read_bytes())
    else:
        with ZipFile(Path(__file__).with_name("counties_2021.zip")) as archive:
            features = json.loads(archive.read(state_code + ".json"))
    for feature in features:
        jurisdiction = counties().get(feature["id"])
        if jurisdiction:
            feature["properties"]["NAME"] = jurisdiction[1].removesuffix(" County")
    return features


@lru_cache(maxsize=64)
def map_view(state_code):
    xs, ys = [], []
    for feature in boundaries(state_code):
        geometry = feature["geometry"]
        polygons = geometry["coordinates"]
        if geometry["type"] == "Polygon":
            polygons = [polygons]
        for polygon in polygons:
            for lon, lat in polygon[0]:
                xs.append(lon - 360 if state_code == "AK" and lon > 0 else lon)
                ys.append(math.asinh(math.tan(math.radians(lat))))
    xspan = (max(xs) - min(xs)) / 360
    yspan = (max(ys) - min(ys)) / (2 * math.pi)
    return dict(longitude=(max(xs) + min(xs)) / 2,
                latitude=math.degrees(math.atan(math.sinh((max(ys) + min(ys)) / 2))),
                zoom=math.log2(min(340 / xspan, 250 / yspan) / 512))
