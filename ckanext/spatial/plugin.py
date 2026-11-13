import mimetypes
from logging import getLogger

import geojson

try:
    from shapely.errors import GeometryTypeError
except ImportError:
    # Previous version of shapely uses ValueError and TypeError
    GeometryTypeError = (ValueError, TypeError)

import ckantoolkit as tk

from ckan import plugins as p
from ckan.lib.navl.validators import ignore_missing
from ckan.lib.search import SearchError
from ckan.lib.helpers import json

from ckanext.spatial import logic
from ckanext.spatial.cli import get_commands
from ckanext.spatial.lib import normalize_bbox, validate_polygon
from ckanext.spatial.search import search_backends
from ckanext.spatial import helpers as spatial_helpers


config = tk.config

log = getLogger(__name__)

DEFAULT_SEARCH_BACKEND = "solr-bbox"
ALLOWED_SEARCH_BACKENDS = [
    "solr-bbox",
    "solr-spatial-field",
]


class SpatialMetadata(p.SingletonPlugin):

    p.implements(p.IPackageController, inherit=True)
    p.implements(p.IConfigurer, inherit=True)
    p.implements(p.ITemplateHelpers, inherit=True)


    # IConfigure

    def update_config(self, config):
        ''' Set up the resource library, public directory and
        template directory for all the spatial extensions
        '''
        tk.add_public_directory(config, 'public')
        tk.add_template_directory(config, 'templates')
        tk.add_resource('assets', 'ckanext-spatial')

        # Add media types for common extensions not included in the mimetypes
        # module
        mimetypes.add_type('application/json', '.geojson')
        mimetypes.add_type('application/gml+xml', '.gml')

    # IPackageController

    def after_create(self, context, data_dict):
        return self.after_dataset_create(context, data_dict)

    def after_dataset_create(self, context, data_dict):
        self.check_spatial_extra(data_dict)

    def after_update(self, context, data_dict):
        return self.after_dataset_update(context, data_dict)

    def after_dataset_update(self, context, data_dict):
        self.check_spatial_extra(data_dict, update=True)

    def check_spatial_extra(self, dataset_dict, update=False):
        '''
        For a given dataset, looks at the spatial extent (as given in the
        "spatial" field/extra in GeoJSON format) and stores it in the database.
        '''

        dataset_id = dataset_dict["id"]
        geometry = dataset_dict.get("spatial")

        if not geometry:
            # Check extras
            for extra in dataset_dict.get("extras", []):
                if extra["key"] == "spatial":
                    geometry = extra["value"]

        if not geometry:
            return

        # Check valid JSON
        try:
            log.debug("Received geometry: {}".format(geometry))

            geometry = geojson.loads(str(geometry))
        except ValueError as e:
            error_dict = {
                "spatial": ["Error decoding JSON object: {}".format(str(e))]}
            raise tk.ValidationError(error_dict)

        if not hasattr(geometry, "is_valid") or not geometry.is_valid:
            msg = "Error: Wrong GeoJSON object"
            if hasattr(geometry, "errors"):
                msg = msg + ": {}".format(geometry.errors())
            error_dict = {"spatial": [msg]}
            raise tk.ValidationError(error_dict)

    # ITemplateHelpers

    def get_helpers(self):
        return {
            "get_reference_date": spatial_helpers.get_reference_date,
            "get_responsible_party": spatial_helpers.get_responsible_party,
            "get_common_map_config": spatial_helpers.get_common_map_config,
            "spatial_widget_expands": spatial_helpers.spatial_widget_expands,
            "spatial_default_extent": spatial_helpers.spatial_default_extent,
            "spatial_get_map_initial_max_zoom":
                spatial_helpers.spatial_get_map_initial_max_zoom,
        }


class SpatialQuery(p.SingletonPlugin):

    p.implements(p.IPackageController, inherit=True)
    p.implements(p.IConfigurer, inherit=True)
    p.implements(p.IActions)
    p.implements(p.IBlueprint)
    p.implements(p.IClick)

    # IBlueprint

    def get_blueprint(self):
        from ckanext.spatial.views import api
        return [api]

    def _get_search_backend(self):
        search_backend = config.get(
            "ckanext.spatial.search_backend", DEFAULT_SEARCH_BACKEND)

        if search_backend not in ALLOWED_SEARCH_BACKENDS:
            raise ValueError(
                "Unknown spatial search backend: {}. Allowed values are: {}".format(
                    search_backend, ALLOWED_SEARCH_BACKENDS)
            )

        if search_backend == "solr":
            log.warning(
                "The `solr` spatial search backend has been renamed to `solr-bbox`, "
                "please update your configuration"
            )
            search_backend = "solr-bbox"

        return search_backend

    # IConfigure

    def update_config(self, config):

        search_backend = self._get_search_backend()

        qp = None
        if search_backend == "solr-bbox":
            qp = "frange"
        elif search_backend == "solr-spatial-field":
            qp = "field"
        if qp:
            if not config.get("ckan.search.solr_allowed_query_parsers"):
                config["ckan.search.solr_allowed_query_parsers"] = []
            config["ckan.search.solr_allowed_query_parsers"].append(qp)

    def update_config_schema(self, schema):
        schema.update({
            'ckanext.spatial.default_extent': [ignore_missing]
        })
        return schema

    # IActions

    def get_actions(self):
        return {
            'spatial_query_geo': logic.spatial_query_geo,
            'spatial_query_geo_package_search':
                logic.spatial_query_geo_package_search,
            'spatial_query_geo_heatmap': logic.spatial_query_geo_heatmap,
        }

    # IPackageController

    def before_index(self, pkg_dict):
        return self.before_dataset_index(pkg_dict)

    def before_search(self, search_params):
        return self.before_dataset_search(search_params)

    def before_dataset_index(self, pkg_dict):

        search_backend = self._get_search_backend()

        if search_backend not in ("solr-bbox", "solr-spatial-field"):
            return pkg_dict

        # Upstream only looks at `extras_spatial`, but harvested datasets reach
        # the index with the geometry under `spatial` instead. Accept either and
        # normalise onto `spatial`, which is what the backends read.
        geometry = pkg_dict.get('spatial') or pkg_dict.get('extras_spatial')
        if not geometry:
            return pkg_dict
        pkg_dict['spatial'] = geometry

        pkg_dict = search_backends[search_backend]().index_dataset(pkg_dict)

        if search_backend == "solr-bbox":
            self._expand_degenerate_bbox(pkg_dict)

        # Coupled resources are URL -> uuid links, they are not needed in SOLR
        # and might be huge if there are lot of coupled resources
        pkg_dict.pop('coupled-resource', None)
        pkg_dict.pop('extras_coupled-resource', None)

        # Upstream drops the GeoJSON as well, on the grounds that nothing
        # needs it once the geometry is in `spatial_geom`. CIOOS does: the
        # homepage and search maps draw their dataset-extent overlay from an
        # `fl=spatial` query (cioos_get_dataset_extents_url in
        # ckanext-cioos_theme), and solr/schema.xml declares `spatial` as a
        # stored string for exactly that. Dropping it leaves the overlay
        # checkbox toggling a layer that never has anything in it.
        #
        # Only the extras_ duplicate goes.
        pkg_dict.pop('extras_spatial', None)

        return pkg_dict

    @staticmethod
    def _expand_degenerate_bbox(pkg_dict):
        """
        The solr-bbox backend indexes `shape.bounds`, so a Point becomes a
        zero-area bbox. The backend's `fq` is a `{!frange incl=false l=0 u=1}`
        over the intersection ratio, which is 0 for a zero-area box, so such
        datasets can never match a bbox search. Nudge the bounds outwards by
        ~1m so they stay findable.
        """
        offset = 0.00001
        if pkg_dict.get('minx') is None:
            return

        if pkg_dict['minx'] == pkg_dict['maxx']:
            pkg_dict['minx'] -= offset
            pkg_dict['maxx'] += offset
        if pkg_dict['miny'] == pkg_dict['maxy']:
            pkg_dict['miny'] -= offset
            pkg_dict['maxy'] += offset

        pkg_dict['bbox_area'] = (
            (pkg_dict['maxx'] - pkg_dict['minx'])
            * (pkg_dict['maxy'] - pkg_dict['miny'])
        )

    def before_dataset_search(self, search_params):

        search_backend = self._get_search_backend()

        extras = search_params.get('extras') or {}
        input_poly = extras.get('ext_poly', None)
        input_bbox = extras.get('ext_bbox', None)

        if input_poly:
            search_params = self._params_for_polygon_search(
                search_backend, input_poly, search_params)

        elif input_bbox:
            bbox = normalize_bbox(input_bbox)

            if not bbox:
                raise SearchError('Wrong bounding box provided')

            search_params = search_backends[search_backend]().search_params(
                bbox, search_params)

        return search_params

    def _params_for_polygon_search(self, search_backend, input_poly,
                                   search_params):
        """
        Filter by an arbitrary WKT polygon.

        This replaces the old PostGIS `polygon_query`. On the
        `solr-spatial-field` backend the polygon is pushed down to Solr as a
        true `Intersects` against the indexed geometry. The `solr-bbox` backend
        only stores an envelope, so the polygon is degraded to its bounding box
        there and the result set is a superset.
        """
        poly = validate_polygon(input_poly)
        if not poly:
            raise SearchError(
                'Wrong polygon provided. one of [POLYGON((x1 y1,x2 y2, ....)) '
                '| MULTIPOLYGON(((x1 y1,x2 y2, ....)),((x1 y1,x2 y2, ....)))] '
                '| BOX(minx,miny,maxx,maxy) expected')

        # BOX(...) is just a bbox in disguise; let the backend handle it.
        if poly.upper().startswith('BOX'):
            bbox = normalize_bbox(poly[4:-1])
            if not bbox:
                raise SearchError('Wrong bounding box provided')
            return search_backends[search_backend]().search_params(
                bbox, search_params)

        if search_backend != 'solr-spatial-field':
            bbox = self._bbox_from_wkt(poly)
            if not bbox:
                raise SearchError('Wrong polygon provided')
            log.warning(
                'Polygon search on the %s backend falls back to the polygon '
                'bounding box; use solr-spatial-field for exact results',
                search_backend)
            return search_backends[search_backend]().search_params(
                bbox, search_params)

        field = config.get(
            'ckanext.spatial.solr_geom_field_name', 'spatial_geom')

        search_params['fq_list'] = search_params.get('fq_list', [])
        search_params['fq_list'].append(
            '{{!field f={field}}}Intersects({poly})'.format(
                field=field, poly=poly))

        return search_params

    @staticmethod
    def _bbox_from_wkt(poly):
        import shapely.wkt

        try:
            bounds = shapely.wkt.loads(poly).bounds
        except Exception as e:
            log.error('Could not parse polygon %s: %s', poly[:100], e)
            return None

        return normalize_bbox(list(bounds))

    # IClick

    def get_commands(self):
        return get_commands()
