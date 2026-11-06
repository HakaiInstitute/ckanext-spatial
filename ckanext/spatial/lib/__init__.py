import logging
import re
import ckantoolkit as tk

config = tk.config

log = logging.getLogger(__name__)


def get_srid(crs):
    """Returns the SRID for the provided CRS definition
    The CRS can be defined in the following formats
    - urn:ogc:def:crs:EPSG::4326
    - EPSG:4326
    - 4326
    """

    if ":" in crs:
        crs = crs.split(":")
        srid = crs[len(crs) - 1]
    else:
        srid = crs

    return int(srid)


def normalize_bbox(bbox_values):
    """
    Ensures a bbox is expressed in a standard dict

    bbox_values may be:
           a string: "-4.96,55.70,-3.78,56.43"
           or a list [-4.96, 55.70, -3.78, 56.43]
           or a list of strings ["-4.96", "55.70", "-3.78", "56.43"]

    ordered as MinX, MinY, MaxX, MaxY.

    Returns a dict with the keys:

       {
            "minx": -4.96,
            "miny": 55.70,
            "maxx": -3.78,
            "maxy": 56.43
        }

    If there are any problems parsing the input it returns None.
    """

    if isinstance(bbox_values, str):
        bbox_values = bbox_values.split(",")

    if len(bbox_values) != 4:
        return None

    try:
        bbox = {}
        bbox["minx"] = float(bbox_values[0])
        bbox["miny"] = float(bbox_values[1])
        bbox["maxx"] = float(bbox_values[2])
        bbox["maxy"] = float(bbox_values[3])
    except ValueError:
        return None

    return bbox


def fit_bbox(bbox_dict):
    """
    Ensures that all coordinates in a bounding box
    fall within -180, -90, 180, 90 degrees

    Accepts a dict with the following keys:

       {
            "minx": -4.96,
            "miny": 55.70,
            "maxx": -3.78,
            "maxy": 56.43
        }

    """

    def _adjust_longitude(value):
        if value < -180 or value > 180:
            value = value % 360
            if value < -180:
                value = 360 + value
            elif value > 180:
                value = -360 + value
        return value

    def _adjust_latitude(value):
        if value < -90 or value > 90:
            value = value % 180
            if value < -90:
                value = 180 + value
            elif value > 90:
                value = -180 + value
        return value

    return {
        "minx": _adjust_longitude(bbox_dict["minx"]),
        "maxx": _adjust_longitude(bbox_dict["maxx"]),
        "miny": _adjust_latitude(bbox_dict["miny"]),
        "maxy": _adjust_latitude(bbox_dict["maxy"]),
    }


def fit_linear_ring(lr):

    bbox = {
        "minx": lr[0][0],
        "maxx": lr[2][0],
        "miny": lr[0][1],
        "maxy": lr[2][1],
    }

    bbox = fit_bbox(bbox)

    return [
        (bbox["minx"], bbox["maxy"]),
        (bbox["minx"], bbox["miny"]),
        (bbox["maxx"], bbox["miny"]),
        (bbox["maxx"], bbox["maxy"]),
        (bbox["minx"], bbox["maxy"]),
    ]


def validate_polygon(poly_wkt):
    """
    Ensures a polygon or multipolygon is expressed in well known text.

    poly_wkt may be:
           a polygon string: "POLYGON((x1 y1,x2 y2, ....))"
           or a multipolygon string:
               "MULTIPOLYGON(((x1 y1,x2 y2, ....)),((x1 y1,x2 y2, ....)))"
           or a box string: "BOX(minx,miny,maxx,maxy)"
    and returns the same WKT, or None if the validation failed.

    Note that multipolygon internal rings are not supported, external rings
    only. This "MULTIPOLYGON(((...)),((...)))" is valid but
    "MULTIPOLYGON(((...)),(...))" is not.
    """

    regex_poly = r"^POLYGON\(\(-?\d+\.?\d* -?\d+\.?\d*(?:, -?\d+\.?\d* -?\d+\.?\d*)*\)\)"
    regex_multipoly = r"^MULTIPOLYGON\(\(\(-?\d+\.?\d* -?\d+\.?\d*(?:, -?\d+\.?\d* -?\d+\.?\d*)*(?:\)\),\(\(-?\d+\.?\d* -?\d+\.?\d*(?:, -?\d+\.?\d* -?\d+\.?\d*)*)*\)\)\)"
    regex_box = r"^BOX\(-?\d+\.?\d*,-?\d+\.?\d*,-?\d+\.?\d*,-?\d+\.?\d*\)"

    if not isinstance(poly_wkt, str):
        return None

    for regex in (regex_poly, regex_multipoly, regex_box):
        if re.match(regex, poly_wkt, re.IGNORECASE):
            return poly_wkt

    return None


def fit_geometry_to_globe(geometry):
    """Bring a GeoJSON geometry inside -180..180, splitting it if it crosses
    the antimeridian. Returns the input unchanged if it is already in range,
    or if the fix is unavailable or fails.

    Two things put geometry outside the globe in practice: the 0..360
    convention common in oceanography, where -165.4 is written as 194.6, and
    extents that genuinely straddle the antimeridian, which have to be cut
    into one piece per side and returned as a MultiPolygon.

    The json round-trip at the end is load-bearing. antimeridian returns
    coordinates as tuples, and CKAN's validation rejects those - confusingly,
    by reporting an unrelated required field as missing rather than anything
    about the geometry.
    """
    import json

    if not geometry:
        return geometry

    try:
        import shapely.geometry
        minx, _, maxx, _ = shapely.geometry.shape(geometry).bounds
    except Exception as e:
        log.debug("Could not read geometry bounds: %s", e)
        return geometry

    if -180 <= minx and maxx <= 180:
        return geometry

    try:
        import antimeridian
    except ImportError:
        log.warning(
            "Geometry spans the antimeridian but the `antimeridian` package "
            "is not installed, leaving it unchanged")
        return geometry

    try:
        # fix_winding corrects clockwise exterior rings, which are common in
        # harvested data, instead of only warning about them.
        fixed = antimeridian.fix_geojson(geometry, fix_winding=True)
        return json.loads(json.dumps(fixed))
    except Exception as e:
        log.error("Could not fit geometry to the globe: %s", e)
        return geometry


def repair_invalid_geometry(geometry):
    """Resolve self-intersections so a geometry can be indexed.

    The search backends drop anything shapely reports as invalid with "Wrong
    geometry, not indexing", which makes the dataset unfindable by location.
    Self-intersecting rings are common in harvested coastline polygons.

    shapely's make_valid resolves the intersection without moving the extent -
    the repaired shape has the same bounds, and is typically a MultiPolygon.
    Compared with the obvious alternative of falling back to the bounding
    envelope, it is far more precise: on this catalogue's polygons the
    envelope is over four times the area.

    Returns the input unchanged if it is already valid or cannot be repaired.
    """
    import json

    if not geometry:
        return geometry

    try:
        import shapely.geometry
        from shapely.validation import make_valid
        shape = shapely.geometry.shape(geometry)
    except Exception as e:
        log.debug("Could not read geometry: %s", e)
        return geometry

    if shape.is_valid:
        return geometry

    try:
        repaired = make_valid(shape)
        if not repaired.is_valid or repaired.is_empty:
            return geometry
        # json round-trip: shapely's mapping() yields tuples, which CKAN's
        # validation rejects.
        fixed = json.loads(json.dumps(shapely.geometry.mapping(repaired)))
    except Exception as e:
        log.error("Could not repair invalid geometry: %s", e)
        return geometry

    log.debug("Repaired invalid geometry as %s", fixed.get("type"))
    return fixed
