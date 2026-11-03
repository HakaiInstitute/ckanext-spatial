import logging
import urllib

from ckantoolkit import side_effect_free, get_action

from ckanext.spatial.lib import get_srid, normalize_bbox, validate_polygon

log = logging.getLogger(__name__)

# package_search caps `rows`; page through it to collect every match.
_PAGE_SIZE = 1000

WGS84 = 4326


def _bbox_to_wkt(bbox):
    return (
        'POLYGON(({minx} {miny}, {minx} {maxy}, {maxx} {maxy}, '
        '{maxx} {miny}, {minx} {miny}))'.format(**bbox)
    )


def _reproject(wkt, srid):
    """Transform a WKT geometry from `srid` into WGS84."""
    import shapely.ops
    import shapely.wkt
    from pyproj import Transformer

    transformer = Transformer.from_crs(
        'EPSG:{}'.format(srid), 'EPSG:{}'.format(WGS84), always_xy=True)

    return shapely.ops.transform(
        transformer.transform, shapely.wkt.loads(wkt)).wkt


def _spatial_extras(data_dict):
    """
    Turn the `bbox`/`poly` (+ optional `crs`) arguments into the `extras`
    that SpatialQuery.before_dataset_search understands.
    """
    srid = get_srid(str(data_dict['crs'])) if 'crs' in data_dict else None

    if 'bbox' in data_dict:
        bbox = normalize_bbox(data_dict['bbox'])
        if not bbox:
            return None
        if srid and srid != WGS84:
            return {'ext_poly': _reproject(_bbox_to_wkt(bbox), srid)}
        return {'ext_bbox': '{minx},{miny},{maxx},{maxy}'.format(**bbox)}

    if 'poly' in data_dict:
        poly = validate_polygon(urllib.parse.unquote_plus(data_dict['poly']))
        if not poly:
            return None
        if poly.upper().startswith('BOX'):
            bbox = normalize_bbox(poly[4:-1])
            if not bbox:
                return None
            poly = _bbox_to_wkt(bbox)
        if srid and srid != WGS84:
            poly = _reproject(poly, srid)
        return {'ext_poly': poly}

    return None


@side_effect_free
def spatial_query_geo(context, data_dict):
    """
    Return the ids of every dataset whose extent intersects the given
    geometry, as {'count': n, 'results': [id, ...]}.

    Returns [] when neither `bbox` nor `poly` was supplied, which is what the
    PostGIS-backed implementation did.
    """
    extras = _spatial_extras(data_dict)
    if not extras:
        return []

    ids = []
    count = 0
    start = 0
    while True:
        result = get_action('package_search')(context, {
            'q': '*:*',
            'fl': 'id',
            'rows': _PAGE_SIZE,
            'start': start,
            'extras': extras,
        })
        count = result['count']
        ids.extend(pkg['id'] for pkg in result['results'])

        start += _PAGE_SIZE
        if start >= count or not result['results']:
            break

    return dict(count=len(ids), results=ids)


@side_effect_free
def spatial_query_geo_package_search(context, data_dict):
    """
    A `package_search` that additionally filters by `bbox` or `poly`.
    """
    search_params = dict(data_dict)
    search_params.pop('bbox', None)
    search_params.pop('poly', None)
    search_params.pop('crs', None)

    extras = _spatial_extras(data_dict)
    if extras:
        search_params['extras'] = dict(search_params.get('extras') or {})
        search_params['extras'].update(extras)

    return get_action('package_search')(context, search_params)
