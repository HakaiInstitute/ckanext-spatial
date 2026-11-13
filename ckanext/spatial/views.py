# -*- coding: utf-8 -*-

import logging

from flask import Blueprint, make_response

import ckan.lib.helpers as h
import ckan.plugins.toolkit as tk
from ckantoolkit import request
from ckan.views.api import _finish_ok, _finish_bad_request

from ckanext.spatial import logic
from ckanext.spatial import util


log = logging.getLogger(__name__)


api = Blueprint("spatial_api", __name__)

ERROR_400_MSG = (
    'Please provide a suitable "bbox" parameter [minx,miny,maxx,maxy], '
    'or "poly" parameter [POLYGON((x1 y1,x2 y2, ....)) '
    '| MULTIPOLYGON(((x1 y1,x2 y2, ....)),((x1 y1,x2 y2, ....)))] '
    '| BOX(minx,miny,maxx,maxy)'
)


def _request_data():
    if request.method == "POST":
        return request.get_json()
    return request.args.to_dict()


def spatial_query_geo_view(register):
    try:
        output = logic.spatial_query_geo(None, _request_data())
    except Exception as e:
        return _finish_bad_request(ERROR_400_MSG + "\n\n" + str(e))

    return _finish_ok(output)


def spatial_query_geo_package_search_view(register):
    try:
        output = logic.spatial_query_geo_package_search(None, _request_data())
    except Exception as e:
        return _finish_bad_request(ERROR_400_MSG + "\n\n" + str(e))

    return _finish_ok(output)


def spatial_query_geo_heatmap_view(register):
    # Called through get_action rather than straight into logic, unlike the two
    # above: this one queries Solr itself and so needs a context with `user`
    # and `auth_user_obj` in it to build the permission_labels filter. The
    # get_action wrapper is what populates those.
    try:
        output = tk.get_action("spatial_query_geo_heatmap")(
            {}, _request_data())
    except Exception as e:
        return _finish_bad_request(str(e))

    return _finish_ok(output)


api.add_url_rule(
    "/api/2/search/<register>/geo",
    endpoint="geo",
    methods=["GET", "POST"],
    view_func=spatial_query_geo_view,
)
api.add_url_rule(
    "/api/3/search/<register>/geo_package_search",
    endpoint="geo_package_search",
    methods=["GET", "POST"],
    view_func=spatial_query_geo_package_search_view,
)
api.add_url_rule(
    "/api/3/search/<register>/geo_heatmap",
    endpoint="geo_heatmap",
    methods=["GET", "POST"],
    view_func=spatial_query_geo_heatmap_view,
)


harvest_metadata = Blueprint("spatial_harvest_metadata", __name__)


def harvest_object_redirect_xml(id):
    return h.redirect_to("/harvest/object/{}".format(id))


def harvest_object_redirect_html(id):
    return h.redirect_to("/harvest/object/{}/html".format(id))


def display_xml_original(id):
    content = util.get_harvest_object_original_content(id)

    if not content:
        return tk.abort(404)

    headers = {"Content-Type": "application/xml; charset=utf-8"}

    if "<?xml" not in content.split("\n")[0]:
        content = u'<?xml version="1.0" encoding="UTF-8"?>\n' + content
    return make_response((content, 200, headers))


def display_html(id):
    content = util.get_harvest_object_content(id)

    if not content:
        return tk.abort(404)
    headers = {"Content-Type": "text/html; charset=utf-8"}

    xslt_package, xslt_path = util.get_xslt()
    content = util.transform_to_html(content, xslt_package, xslt_path)
    return make_response((content, 200, headers))


def display_html_original(id):
    content = util.get_harvest_object_original_content(id)

    if content is None:
        return tk.abort(404)
    headers = {"Content-Type": "text/html; charset=utf-8"}

    xslt_package, xslt_path = util.get_xslt(original=True)
    content = util.transform_to_html(content, xslt_package, xslt_path)
    return make_response((content, 200, headers))


harvest_metadata.add_url_rule(
    "/api/2/rest/harvestobject/<id>/xml", view_func=harvest_object_redirect_xml
)
harvest_metadata.add_url_rule(
    "/api/2/rest/harvestobject/<id>/html", view_func=harvest_object_redirect_html
)

harvest_metadata.add_url_rule(
    "/harvest/object/<id>/original", view_func=display_xml_original
)
harvest_metadata.add_url_rule("/harvest/object/<id>/html", view_func=display_html)
harvest_metadata.add_url_rule(
    "/harvest/object/<id>/html/original", view_func=display_html_original
)
