# encoding: utf-8
import click



def get_commands():
    return [
        spatial_validation,
        spatial,
    ]


@click.group(u"spatial-validation", short_help=u"Spatial formats validation commands")
def spatial_validation():
    pass


@spatial_validation.command()
@click.argument('pkg', required=False)
def report(pkg):
    """
    Performs validation on the harvested metadata, either for all
    packages or the one specified.
    """
    from ckanext.spatial.util import report
    return report(pkg)


@spatial_validation.command('report-csv')
@click.argument('filepath')
def report_csv(filepath):
    """
    Performs validation on all the harvested metadata in the db and
    writes a report in CSV format to the given filepath.
    """
    from ckanext.spatial.util import report_csv
    return report_csv(filepath)


@spatial_validation.command('file')
@click.argument('filepath')
def validate_file(filepath):
    """Performs validation on the given metadata file."""
    from ckanext.spatial.util import validate_file
    return validate_file(filepath)


@click.group(u"spatial", short_help=u"Spatial geometry commands")
def spatial():
    pass


@spatial.command()
@click.option("--commit", is_flag=True,
              help="Write the changes. Without this the command only reports.")
@click.argument("pkg", required=False)
def fit_to_globe(commit, pkg):
    """Fit stored dataset extents onto -180..180.

    Rewrites `spatial` extras whose longitudes fall outside the globe, either
    because they use the 0..360 convention common in oceanography (-165.4
    written as 194.6) or because the extent genuinely straddles the
    antimeridian, in which case it is split into a MultiPolygon.

    ckanext-spatial already does this at index time, but only for the search
    index. This fixes the stored value, which is what the map widget, the DCAT
    and schema.org output and the /geo endpoints read.

    Reports by default; pass --commit to write. Re-index afterwards.
    """
    import json
    import shapely.geometry
    import ckan.model as model
    import ckan.logic as logic

    try:
        import antimeridian
    except ImportError:
        raise click.ClickException(
            "the `antimeridian` package is required: pip install antimeridian")

    site_user = logic.get_action("get_site_user")({"ignore_auth": True}, {})
    context = {"user": site_user["name"], "ignore_auth": True}

    ids = [pkg] if pkg else [
        r[0] for r in model.Session.execute(model.sa.text(
            "SELECT id FROM package WHERE state='active' AND extras ? 'spatial'"
        )).fetchall()]

    changed = skipped = failed = 0
    for pkg_id in ids:
        data = logic.get_action("package_show")(dict(context), {"id": pkg_id})
        raw = data.get("spatial") or next(
            (e["value"] for e in data.get("extras", []) if e["key"] == "spatial"), None)
        if not raw:
            continue

        geometry = json.loads(raw) if isinstance(raw, str) else raw
        try:
            minx, _, maxx, _ = shapely.geometry.shape(geometry).bounds
        except Exception as e:
            click.echo(u"  {}: unreadable geometry ({})".format(data["name"], e))
            failed += 1
            continue

        if -180 <= minx and maxx <= 180:
            skipped += 1
            continue

        try:
            fixed = antimeridian.fix_geojson(geometry, fix_winding=True)
        except Exception as e:
            click.echo(u"  {}: could not fit ({})".format(data["name"], e))
            failed += 1
            continue

        click.echo(u"  {}: [{:.1f}, {:.1f}] -> {}".format(
            data["name"], minx, maxx, fixed["type"]))
        changed += 1

        if commit:
            extras = [e for e in data.get("extras", []) if e["key"] != "spatial"]
            extras.append({"key": "spatial", "value": json.dumps(fixed)})
            data["extras"] = extras
            data.pop("spatial", None)
            logic.get_action("package_update")(dict(context), data)

    click.echo(u"{} to fit, {} already in range, {} failed{}".format(
        changed, skipped, failed, "" if commit else " (dry run, use --commit)"))
