/* Module for handling the spatial querying
 */
this.ckan.module('spatial-query', function ($, _) {

  return {
    options: {
      i18n: {},
      style: {
        color: "#F06F64",
        weight: 2,
        opacity: 1,
        fillColor: "#F06F64",
        fillOpacity: 0.1,
        clickable: false,
      },
      default_extent: [
        [90, 180],
        [-90, -180],
      ],
    },
    template: {
      buttons: [
        '<div id="dataset-map-edit-buttons">',
        '<a href="javascript:;" class="btn cancel">Cancel</a> ',
        '<a href="javascript:;" class="btn apply disabled">Apply</a>',
        "</div>",
      ].join(""),
    },

    initialize: function () {
      var module = this;
      $.proxyAll(this, /_on/);

      var user_default_extent = this.el.data("default_extent");
      if (user_default_extent) {
        if (user_default_extent instanceof Array) {
          // Assume it's a pair of coords like [[90, 180], [-90, -180]]
          module.options.default_extent = user_default_extent;
        } else if (user_default_extent instanceof Object) {
          // Assume it's a GeoJSON bbox
          module.options.default_extent = new L.GeoJSON(
            user_default_extent
          ).getBounds();
        }
      }
      this.el.ready(this._onReady);
    },

    _getParameterByName: function (name) {
      var url = new URL(window.location.href);
      var search_params = url.searchParams;
      return search_params.get(name);
    },

    _removeParameterByName: function (name) {
      var url = new URL(window.location.href);
      var search_params = url.searchParams;
      search_params.delete(name);
      url.search = search_params.toString();
      window.history.pushState({}, "", url.toString());
    },

    _drawExtentFromCoords: function (xmin, ymin, xmax, ymax) {
      if ($.isArray(xmin)) {
        var coords = xmin;
        xmin = coords[0];
        ymin = coords[1];
        xmax = coords[2];
        ymax = coords[3];
      }
      return new L.Rectangle(
        [
          [ymin, xmin],
          [ymax, xmax],
        ],
        this.options.style
      );
    },

    _drawExtentFromGeoJSON: function (geom) {
      return new L.GeoJSON(geom, { style: this.options.style });
    },

    _onReady: function () {
      var module = this;
      var map;
      var extentLayer;
      var previous_box;
      var previous_extent;
      var is_expanded = false;
      var should_zoom = true;
      var form = $("#dataset-search");

      // CKAN 2.1
      if (!form.length) {
        form = $(".search-form");
      }

      var buttons;

      // Add necessary fields to the search form if not already created
      $(["ext_bbox", "ext_prev_extent", "ext_layers"]).each(function (index, item) {
        if ($("#" + item).length === 0) {
          $('<input type="hidden" />')
            .attr({ id: item, name: item })
            .appendTo(form);
        }
      });

      // OK map time
      map = ckan.commonLeafletMap(
        "dataset-map-container",
        module.options.map_config,
        {
          attributionControl: false,
          drawControlTooltips: false,
          fullscreenControl: true,
          fullscreenControlOptions: {
            position: "topleft",
          },
        }
      );

      // Initialize the draw control
      map.addControl(
        new L.Control.Draw({
          position: "topright",
          draw: {
            polyline: false,
            polygon: false,
            circle: false,
            marker: false,
            circlemarker: false,
            rectangle: { shapeOptions: module.options.style },
          },
        })
      );

      L.Control.RemoveAll = L.Control.extend({
        options: {
          position: "topright",
        },
        onAdd: function (map) {
          var controlDiv = L.DomUtil.create(
            "div",
            "leaflet-draw-toolbar leaflet-bar"
          );
          L.DomEvent.addListener(
            controlDiv,
            "click",
            L.DomEvent.stopPropagation
          )
            .addListener(controlDiv, "click", L.DomEvent.preventDefault)
            .addListener(controlDiv, "click", function () {
              if (extentLayer) {
                map.removeLayer(extentLayer);
                var url = new URL(window.location.href);
                var search_params = url.searchParams;
                search_params.delete("ext_bbox");
                search_params.delete("ext_location");
                url.search = search_params.toString();
                window.location.href = url.toString();
              }
            });

          var controlUI = L.DomUtil.create(
            "a",
            "leaflet-draw-edit-remove",
            controlDiv
          );
          controlUI.title = "Clear";
          controlUI.href = "#";
          return controlDiv;
        },
      });
      var removeAllControl = new L.Control.RemoveAll();
      map.addControl(removeAllControl);

      var orangeIcon = new L.Icon({
        iconUrl:
          "https://raw.githubusercontent.com/pointhi/leaflet-color-markers/master/img/marker-icon-orange.png",
        shadowUrl:
          "https://cdnjs.cloudflare.com/ajax/libs/leaflet/0.7.7/images/marker-shadow.png",
        iconSize: [12, 21],
        iconAnchor: [6, 21],
        popupAnchor: [1, -34],
        shadowSize: [21, 21],
      });

      module.options.dataset_extents = L.geoJson.ajax(this.el.data("dataset_extents_url"), {
        middleware: function (data) {
          const filtered_data = data.results.filter(
            obj => !(obj && Object.keys(obj).length === 0 && obj.constructor === Object)
          );
          const json = filtered_data.map((feature) => ({
              "type": "Feature",
              "geometry": JSON.parse(feature.spatial)
            })
          )
          return json;
        },
        style: {
          color: "#fab700",
          weight: 2,
          opacity: 0.8,
          fillColor: "#33a02c",
          fillOpacity: 0,
          clickable: false,
        },
        pointToLayer: function (feature, latlng) {
          if (feature.geometry.type == "Point") {
            return L.marker(latlng, { icon: orangeIcon });
          }
          return;
        },

      });

      var ra_features_url = this.el.data("ra_extents_url")
      if (ra_features_url){
        module.options.ra_extents = L.geoJson.ajax(ra_features_url, {
          style: {
            color: "#3264a8",
            weight: 2,
            opacity: 0.8,
            fillColor: "#33a02c",
            fillOpacity: 0,
            clickable: false,
          },
          onEachFeature: function (feature, layer) {
              if(feature.properties && feature.properties.name){
                layer.bindPopup(feature.properties.name);
              }
            }
        });
      }

      // Bring whatever the extents layer covers into view when it is switched
      // on. On a site-wide search its features fill the map and this does
      // nothing, but filtered down to one organization it can be a single
      // dataset a few km across on a map spanning 29 degrees of longitude -
      // drawn correctly, in the right place, and about four pixels of it.
      //
      // Only ever zooms in: if the features reach past the current view, the
      // view is already showing everything and refitting would pull it back
      // out past the configured region.
      function fitToDatasetExtents() {
        var layer = module.options.dataset_extents;
        if (!layer || !map.hasLayer(layer)) {
          return;
        }
        var bounds = layer.getBounds();
        if (!bounds.isValid() || !map.getBounds().contains(bounds)) {
          return;
        }
        map.fitBounds(bounds, { padding: [12, 12], maxZoom: 12 });
      }

      // L.geoJson.ajax fetches on creation, so by the time the layer control
      // is clicked the data is usually already in - hence both hooks. The
      // guards above make the redundant call a no-op.
      module.options.dataset_extents.on("data:loaded", fitToDatasetExtents);

      // --- Dataset density -------------------------------------------------
      //
      // A grid from Solr's facet.heatmap over the indexed geometry. Each cell
      // counts the extents covering it, so the value is the number of
      // overlapping polygons and the ramp is scaled across the range actually
      // present in the current view rather than a fixed ceiling - zoomed into
      // one inlet, 1-3 overlaps should still spread across the whole ramp.
      //
      // The URL is the extents one with the endpoint swapped. Both take the
      // same q/fq, and that attribute is already rendered with the page's
      // active filters, so deriving it here keeps the grid and the result list
      // showing the same datasets without a second helper to keep in step.
      var heatmapUrl = (this.el.data("dataset_extents_url") || "").replace(
        "geo_package_search",
        "geo_heatmap"
      );

      // Sequential, light-to-dark. Reads as "more" without relying on hue
      // discrimination, and stays clear of the extents layer's orange outline
      // and the RA layer's blue.
      var DENSITY_RAMP = [
        "#ffffb2",
        "#fecc5c",
        "#fd8d3c",
        "#f03b20",
        "#bd0026",
      ];

      // Canvas rather than SVG: a grid is a few hundred to a few thousand
      // rectangles and one <path> each would dwarf the rest of the page.
      var densityRenderer = L.canvas({ padding: 0.1 });
      module.options.dataset_density = L.layerGroup();

      // The ramp is rescaled to each response, so the legend has to carry the
      // numbers or the colours mean nothing - and it is the only place the
      // scale is stated for anyone not hovering individual cells.
      // Top right, below the draw toolbar. The widget is only a couple of
      // hundred pixels tall in the sidebar and the attribution runs the full
      // width of the bottom, so either bottom corner clips the legend in half.
      var densityLegend = L.control({ position: "topright" });
      densityLegend.onAdd = function () {
        var div = L.DomUtil.create("div", "dataset-density-legend");
        div.innerHTML =
          '<span class="label">Overlapping datasets</span>' +
          '<span class="ramp">' +
          DENSITY_RAMP.map(function (color) {
            return '<i style="background:' + color + '"></i>';
          }).join("") +
          "</span>" +
          '<span class="range"><span class="min">0</span>' +
          '<span class="max">0</span></span>';
        return div;
      };

      function updateDensityLegend(grid) {
        var el = densityLegend.getContainer();
        if (!el) {
          return;
        }
        $(".min", el).text(grid ? grid.minCount : 0);
        $(".max", el).text(grid ? grid.maxCount : 0);
      }

      function densityColor(count, min, max) {
        var span = max - min;
        // A grid where every cell holds the same count has no range to encode
        // - filtered to one organization that is often a single dataset - so
        // it gets the middle of the ramp rather than the top of it, which
        // would read as "busiest here" for a count of one.
        var t = span > 0 ? (count - min) / span : 0.5;
        var i = Math.min(
          DENSITY_RAMP.length - 1,
          Math.floor(t * DENSITY_RAMP.length)
        );
        return DENSITY_RAMP[i];
      }

      function drawDensity(grid) {
        module.options.dataset_density.clearLayers();
        updateDensityLegend(grid);
        if (!grid || !grid.columns || !grid.rows || !grid.counts) {
          return;
        }

        var cellW = (grid.maxX - grid.minX) / grid.columns;
        var cellH = (grid.maxY - grid.minY) / grid.rows;

        for (var r = 0; r < grid.counts.length; r++) {
          var row = grid.counts[r];
          // Solr sends null for a row that is entirely empty.
          if (!row) {
            continue;
          }
          for (var c = 0; c < row.length; c++) {
            var count = row[c];
            if (!count) {
              continue;
            }
            // Row 0 is the top of the grid, so latitude counts down from maxY.
            var north = grid.maxY - r * cellH;
            var west = grid.minX + c * cellW;
            L.rectangle(
              [
                [north - cellH, west],
                [north, west + cellW],
              ],
              {
                renderer: densityRenderer,
                stroke: false,
                fillColor: densityColor(
                  count,
                  grid.minCount,
                  grid.maxCount
                ),
                fillOpacity: 0.55,
                interactive: true,
              }
            )
              // The count in text as well as in colour: fill alone would make
              // the value unreadable to anyone who cannot separate the ramp
              // steps (WCAG 1.4.1).
              .bindTooltip(
                count === 1 ? "1 dataset" : count + " datasets",
                { sticky: true }
              )
              .addTo(module.options.dataset_density);
          }
        }
      }

      var densityRequest = null;
      var densityTimer = null;

      function loadDensity() {
        if (!heatmapUrl || !map.hasLayer(module.options.dataset_density)) {
          return;
        }
        var b = map.getBounds();
        var geom = [
          b.getWest(),
          b.getSouth(),
          b.getEast(),
          b.getNorth(),
        ].join(",");
        var url =
          heatmapUrl +
          (heatmapUrl.indexOf("?") === -1 ? "?" : "&") +
          "geom=" +
          encodeURIComponent(geom);

        // The grid resolution is Solr's to choose - it derives the level from
        // the viewport and its own distErrPct, which keeps it under
        // facet.heatmap.maxCells. Asking for a level here is what makes it
        // reply 400 "Too many cells" when zoomed out.
        if (densityRequest) {
          densityRequest.abort();
        }
        densityRequest = $.getJSON(url)
          .done(drawDensity)
          .always(function () {
            densityRequest = null;
          });
      }

      function queueDensity() {
        clearTimeout(densityTimer);
        densityTimer = setTimeout(loadDensity, 250);
      }

      map.on("moveend", queueDensity);

      ext_layers = module._getParameterByName("ext_layers")
      if (ext_layers && ext_layers.includes("dataset_extents")) {
        map.fitBounds(module.options.default_extent);
        map.addLayer(module.options.dataset_extents);
        fitToDatasetExtents();
      }

      if (ext_layers && ext_layers.includes("ra_extents") && ra_features_url) {
        map.addLayer(module.options.ra_extents);
      }

      if (ext_layers && ext_layers.includes("dataset_density")) {
        map.addLayer(module.options.dataset_density);
      }

      var layerControl = new L.control.layers(null, null, { collapsed: true })
        .addOverlay(
          module.options.dataset_extents,
          "<span>Dataset Extents</span>"
        )
        .addOverlay(
          module.options.dataset_density,
          "<span>Dataset Density</span>"
        )
        .setPosition("topleft")
        .addTo(map);   

      if (ra_features_url){
        layerControl.addOverlay(
          module.options.ra_extents,
          "<span>Regional Associations</span>"
        )
      }

      map.on("overlayadd", function (ev) {
        if (ev["name"].includes("Dataset Extents")) {
          $("#ext_layers").val(function(index, value) {
           return [value, "dataset_extents"].filter(Boolean).join(",");
          });
          fitToDatasetExtents();
        }
        if (ev["name"].includes("Regional Associations")) {
          $("#ext_layers").val(function(index, value) {
           return [value, "ra_extents"].filter(Boolean).join(",");
          });
        }
        if (ev["name"].includes("Dataset Density")) {
          $("#ext_layers").val(function(index, value) {
           return [value, "dataset_density"].filter(Boolean).join(",");
          });
          densityLegend.addTo(map);
          loadDensity();
        }
      });

      map.on("overlayremove", function (ev) {
        if (ev["name"].includes("Dataset Extents")) {
          $("#ext_layers").val(function(index, value) {
           return value.replace('dataset_extents', '').split(',').filter(Boolean).join(',');
          });
        }
        if (ev["name"].includes("Regional Associations")) {
          $("#ext_layers").val(function(index, value) {
           return value.replace('ra_extents', '').split(',').filter(Boolean).join(',');
          });
        }
        if (ev["name"].includes("Dataset Density")) {
          $("#ext_layers").val(function(index, value) {
           return value.replace('dataset_density', '').split(',').filter(Boolean).join(',');
          });
          module.options.dataset_density.clearLayers();
          densityLegend.remove();
        }
      });

      // When user finishes drawing the box, record it and add it to the map
      map.on("draw:created", function (e) {
        if (extentLayer) {
          map.removeLayer(extentLayer);
        }
        extentLayer = e.layer;
        $("#ext_bbox").val(extentLayer.getBounds().toBBoxString());
        map.addLayer(extentLayer);
        if (
          String(module.options.spatial_widget_expands).toLowerCase() === "true"
        ) {
          $(".apply", buttons).removeClass("disabled").addClass("btn-primary");
        } else {
          // Eugh, hacky hack. but submitts the query as there is no apply button
          setTimeout(function () {
            map.fitBounds(extentLayer.getBounds());
            submitForm();
          }, 200);
        }
      });

      // Record the current map view so we can replicate it after submitting
      map.on("moveend", function (e) {
        $("#ext_prev_extent").val(map.getBounds().toBBoxString());
      });

      // Ok setup the default state for the map
      var previous_bbox;
      setPreviousBBBox();
      setPreviousExtent();

      // OK, when we expand we shouldn't zoom then
      map.on("zoomstart", function (e) {
        should_zoom = false;
      });

      // Is there an existing box from a previous search?
      function setPreviousBBBox() {
        previous_bbox = module._getParameterByName("ext_bbox");
        if (previous_bbox) {
          $("#ext_bbox").val(previous_bbox);
          extentLayer = module._drawExtentFromCoords(previous_bbox.split(","));
          map.addLayer(extentLayer);
          map.fitBounds(extentLayer.getBounds());
        }
      }

      // Is there an existing extent from a previous search?
      function setPreviousExtent() {
        previous_extent = module._getParameterByName("ext_prev_extent");
        if (previous_extent) {
          coords = previous_extent.split(",");
          map.fitBounds([
            [coords[1], coords[0]],
            [coords[3], coords[2]],
          ]);
          module._removeParameterByName("ext_prev_extent");
        } else {
          if (!previous_bbox) {
            map.fitBounds(module.options.default_extent);
          }
        }
      }

      // Reset map view
      function resetMap() {
        L.Util.requestAnimFrame(map.invalidateSize, map, !1, map._container);
      }

      // Add the loading class and submit the form
      function submitForm() {
        setTimeout(function () {
          form.submit();
        }, 800);
      }
    },
  };
});
