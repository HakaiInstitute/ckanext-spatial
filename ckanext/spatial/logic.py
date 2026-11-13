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


# The field SolrSpatialFieldSearchBackend indexes geometry into. Read from
# config so a site that has renamed it still gets a heatmap.
_DEFAULT_GEOM_FIELD = 'spatial_geom'

# Solr refuses a grid whose cell count exceeds facet.heatmap.maxCells (100k by
# default) with a 400, so the grid level is deliberately not taken from the
# caller. Left to Solr, its own distErrPct picks level 3 (a 29x14 grid) for a
# region-wide viewport and level 5 (38x22) for one a degree across - it scales
# with the zoom on its own and cannot overshoot the cap. `gridLevel` and
# `distErrPct` are still accepted for callers that want to override, but
# nothing in the UI passes them.
_HEATMAP_PASSTHROUGH = ('gridLevel', 'distErr', 'distErrPct')


def _heatmap_geom(data_dict):
    """`geom` as minx,miny,maxx,maxy -> the Solr rectangle syntax."""
    geom = data_dict.get('geom')
    if not geom:
        return '["-180 -90" TO "180 90"]'

    bbox = normalize_bbox(geom)
    if not bbox:
        raise ValueError(
            'Invalid "geom"; expected minx,miny,maxx,maxy'
        )

    # Solr rejects a heatmap rectangle that runs outside the field's bounds,
    # which is easy to hit by dragging the map past a pole.
    return '["{minx} {miny}" TO "{maxx} {maxy}"]'.format(
        minx=max(-180.0, float(bbox['minx'])),
        miny=max(-90.0, float(bbox['miny'])),
        maxx=min(180.0, float(bbox['maxx'])),
        maxy=min(90.0, float(bbox['maxy'])),
    )


@side_effect_free
def spatial_query_geo_heatmap(context, data_dict):
    """
    A density grid over the indexed geometry, via Solr's `facet.heatmap`.

    Each cell counts the datasets whose extent covers it, so a cell's value is
    the number of overlapping extents there - not a count of distinct points.

    Takes the same `q` and `fq` as `geo_package_search`, so the same URL with
    the endpoint swapped produces a grid of whatever the search is currently
    showing, plus:

      geom       viewport as minx,miny,maxx,maxy (default: the whole world)
      gridLevel  override Solr's choice of resolution (see above)

    Returns columns/rows, the bounds Solr snapped the grid to, the count
    range, and `counts` as a row-major 2D array. Solr sends `null` for a row
    that is entirely empty and that is passed through as-is.
    """
    # Imported here rather than at module scope: ckan.lib.search pulls in the
    # Solr client, and this module is imported by plugin.py at load time.
    import ckan.lib.plugins as lib_plugins
    from ckan import authz
    from ckan.common import config
    from ckan.lib.search.common import make_connection
    from ckan.lib.search.query import solr_literal

    context = context or {}
    geom_field = config.get(
        'ckanext.spatial.solr_geom_field_name', _DEFAULT_GEOM_FIELD)

    fq = []
    if data_dict.get('fq'):
        fq.append(data_dict['fq'])
    fq.extend(data_dict.get('fq_list') or [])

    # The three filters PackageSearchQuery.run applies for correctness and
    # access control. This action talks to Solr directly - package_search
    # rejects any parameter outside its VALID_SOLR_PARAMETERS allow-list, and
    # facet.heatmap is not on it - so they have to be repeated here rather
    # than inherited. Getting these wrong would leak private datasets into the
    # counts, so they mirror core line for line.
    fq.append('+site_id:%s' % solr_literal(config.get('ckan.site_id')))
    if not any('+state:' in item for item in fq):
        fq.append('+state:active')

    user = context.get('user')
    if context.get('ignore_auth') or (user and authz.is_sysadmin(user)):
        labels = None
    else:
        labels = lib_plugins.get_permission_labels().get_user_dataset_labels(
            context.get('auth_user_obj'))
    if labels is not None:
        fq.append('+permission_labels:(%s)' % ' OR '.join(
            solr_literal(label) for label in labels))

    query = {
        'q': data_dict.get('q') or '*:*',
        'fq': fq,
        'rows': 0,
        'facet': 'true',
        'facet.heatmap': geom_field,
        'facet.heatmap.geom': _heatmap_geom(data_dict),
        'wt': 'json',
        'df': 'text',
        'q.op': 'AND',
    }
    for key in _HEATMAP_PASSTHROUGH:
        if data_dict.get(key):
            query['facet.heatmap.' + key] = data_dict[key]

    conn = make_connection(decode_dates=False)
    log.debug('Heatmap query: %r', query)
    solr_response = conn.search(**query)

    grid = solr_response.facets.get(
        'facet_heatmaps', {}).get(geom_field) or {}
    counts = grid.get('counts_ints2D') or []

    values = [value for row in counts if row for value in row if value]

    return {
        'gridLevel': grid.get('gridLevel'),
        'columns': grid.get('columns', 0),
        'rows': grid.get('rows', 0),
        'minX': grid.get('minX'),
        'maxX': grid.get('maxX'),
        'minY': grid.get('minY'),
        'maxY': grid.get('maxY'),
        # The ramp is scaled across the occupied range, so both ends come back
        # with the grid instead of the client walking it a second time.
        'minCount': min(values) if values else 0,
        'maxCount': max(values) if values else 0,
        'cells': len(values),
        'counts': counts,
    }
