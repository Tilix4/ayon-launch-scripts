import json
import os
from pathlib import Path
import sys
import runpy
import traceback

import pyblish.api
import pyblish.util
from pyblish.api import ValidatorOrder

from ayon_core.pipeline.create import CreateContext
from ayon_core.pipeline import registered_host
from ayon_core.host import IPublishHost
from ayon_core.tools.publisher.models.publish import PublishReportMaker

from ayon_launch_scripts.host_helpers import get_connection_helper
from ayon_launch_scripts.lib import is_success_shutdown

def run_path(path):
    """Run Python script by filepath with current globals"""
    result = runpy.run_path(path,
                            init_globals=globals(),
                            run_name='__main__')
    sys.stdout.flush()
    sys.stderr.flush()
    return result


def main():
    host = registered_host()
    assert host, "Host must already be installed and registered."
    helper = get_connection_helper(host)

    # Wait for host connection before any host operations.
    if helper:
        helper.await_connection()

    filepath = (
        os.environ.get("PUBLISH_WORKFILE")
        or os.environ.get("AYON_LAST_WORKFILE")
    )
    if not filepath:
        raise RuntimeError(
            "Missing publish workfile path in environment. "
            "Use --filepath or ensure start_last_workfile hooks resolved "
            "AYON_LAST_WORKFILE."
        )

    # Get optional inputs
    pre_workfile_scripts = [
        script for script in
        os.environ.get("PUBLISH_PRE_WORKFILE_SCRIPTS", "").split(os.pathsep)
        if script.strip()
    ]
    pre_publish_scripts = [
        script for script in
        os.environ.get("PUBLISH_PRE_SCRIPTS", "").split(os.pathsep)
        if script.strip()
    ]
    post_publish_scripts = [
        script for script in
        os.environ.get("PUBLISH_POST_SCRIPTS", "").split(os.pathsep)
        if script.strip()
    ]

    # TODO: What to do if a host does not auto-install? How to know which host
    #  install to trigger? Can we reliably defer maybe for all hosts?
    if not host:
        host = registered_host()
        assert host, "Must have a registered host active."

    for script in pre_workfile_scripts:
        print(f"Running pre-workfile script: {script}")
        try:
            run_path(script)
        except Exception as exc:
            raise RuntimeError(
                f"Pre-workfile script failed: {script!r}\n"
                f"{traceback.format_exc()}"
            ) from exc
        if is_success_shutdown():
            return

    # Open workfile unless it is already the active file. Harmony can already
    # receive the workfile path at launch, so reopening would restart the host.
    current_workfile = host.get_current_workfile()
    should_open_workfile = True
    if current_workfile:
        try:
            should_open_workfile = (
                os.path.normpath(current_workfile)
                != os.path.normpath(filepath)
            )
        except Exception:
            should_open_workfile = current_workfile != filepath

    if should_open_workfile:
        if not os.path.exists(filepath):
            # Workfile does not exist yet (e.g. first build from empty scene).
            # Keep the currently open scene (e.g. Harmony's temp.zip) so the
            # publish flow can create it from scratch via pre-publish scripts.
            print(
                f"Workfile path does not exist on disk: {filepath!r}."
                " Skipping open; continuing with current scene."
            )
        else:
            print(f"Opening workfile: {filepath}")
            host.open_file(filepath)
    else:
        print(f"Workfile already open: {filepath}")

    # Re-verify connection after file open (heavy operation)
    if helper:
        helper.stabilize_after_operation("file_open")

    for script in pre_publish_scripts:
        print(f"Running pre-publish script: {script}")
        try:
            run_path(script)
        except Exception as exc:
            raise RuntimeError(
                f"Pre-publish script failed: {script!r}\n"
                f"{traceback.format_exc()}"
            ) from exc
        if is_success_shutdown():
            return

    # Re-await connection after pre-publish scripts (save operations may disrupt it)
    if helper:
        helper.stabilize_after_operation("pre_publish_scripts")

    # Trigger publish, catch errors
    success, detail = publish()

    # Skip post-publish scripts and quit on failure
    if not success:
        sys.stdout.flush()
        sys.stderr.flush()
        raise RuntimeError(f"Errors occurred during publishing: {detail or 'Unknown publish failure.'}")

    for script in post_publish_scripts:
        print(f"Running post-publish script: {script}")
        try:
            run_path(script)
        except Exception as exc:
            raise RuntimeError(
                f"Post-publish script failed: {script!r}\n"
                f"{traceback.format_exc()}"
            ) from exc
        if is_success_shutdown():
            return

    # Force all output to be flushed
    sys.stdout.flush()
    sys.stderr.flush()



def publish() -> tuple:
    """Trigger headless publish in host.

    Returns:
        tuple[bool, str]: ``(success, failure_reason)``. ``failure_reason`` is
        an empty string when publish succeeds.
    """
    error_format = "Failed {plugin.__name__}: {error} -- {error.traceback}"

    host = registered_host()
    if isinstance(host, IPublishHost):
        # New publisher host
        create_context = CreateContext(host)

        # TODO: Allow to tweak any values on existing instances
        # if tweak_instances_fn:
        #     tweak_instances_fn(create_context.instances)
        #     create_context.save_changes()
        #     create_context.reset()

        pyblish_context = pyblish.api.Context()
        pyblish_context.data["create_context"] = create_context
        pyblish_plugins = create_context.publish_plugins
        report_maker = PublishReportMaker(
            create_context.creator_discover_result,
            create_context.convertor_discover_result,
            create_context.publish_discover_result,
            [],
        )
    else:
        # Legacy publisher host
        pyblish_context = pyblish.api.Context()  # pyblish default behavior
        pyblish_plugins = pyblish.api.discover()  # pyblish default behavior
        report_maker = None

    # Set publish comment from environment variable if provided
    comment = os.environ.get("PUBLISH_COMMENT")
    if comment:
        pyblish_context.data["comment"] = comment
        print(f"Publish comment set: {comment}")

    # Collect all validation errors
    validation_errors = []
    current_plugin_id = None
    # TODO: Allow a validation to occur and potentially allow certain "Actions"
    #   to trigger on Validators (or other plugins?) if they exist

    # Re-verify host connection before running publish plugins.
    host = registered_host()
    helper = get_connection_helper(host)
    if helper:
        helper.await_connection(required_consecutive=5, stabilization_delay=2.0)

    plugin_count = len(pyblish_plugins) if pyblish_plugins else 0
    for result in pyblish.util.publish_iter(
            context=pyblish_context,
            plugins=pyblish_plugins
    ):
        plugin_name = getattr(result.get("plugin"), "__name__", None)
        # Print progress for the Deadline Ayon Plug-in to set the jobs
        # progress.
        if "progress" in result:
            print("Publishing Progress: {}%".format(result["progress"]))

        plugin = result.get("plugin")
        if plugin:
            for record in (result.get("records") or []):
                print("{}: {}".format(plugin.label, record.msg))
        else:
            for record in (result.get("records") or []):
                print(record.msg)

        if report_maker and plugin:
            if plugin.id != current_plugin_id:
                report_maker.add_plugin_iter(plugin.id, pyblish_context)
                current_plugin_id = plugin.id
            report_maker.add_result(plugin.id, result)
            if not result["error"]:
                report_maker.set_plugin_passed(plugin.id)

        # Handle errors
        if result["error"]:
            # Check if plugin is a Validator (order >= 1.0 and < 2.0)
            is_validator = (
                plugin and
                ValidatorOrder <= plugin.order < ValidatorOrder + 1.0
            )
            # TODO: For new style publisher we only want to DIRECTLY stop
            #  on any error if it's not a Validation error, otherwise we'd want
            #  to report all validation errors
            error_message = error_format.format(**result)
            print(error_message)
            # return False

            if is_validator:
                # Collect validation error, continue to run remaining validators
                validation_errors.append(result)
            else:
                # Non-validator error: stop immediately
                error_message = error_format.format(**result)
                print(error_message)
                _save_report(pyblish_context, report_maker, success=False)
                return False, error_message

    # After all plugins: check if we had validation errors
    if validation_errors:
        print("=" * 80)
        print(f"VALIDATION FAILED: {len(validation_errors)} error(s)")
        print("=" * 80)
        for idx, result in enumerate(validation_errors, 1):
            error_message = error_format.format(**result)
            print(f"  [{idx}] {error_message}")
        failure_reason = error_format.format(**validation_errors[0])
        print("=" * 80)
        _save_report(pyblish_context, report_maker, success=False)
        return False, failure_reason

    _save_report(pyblish_context, report_maker, success=True)
    return True, ""


def _save_report(pyblish_context, report_maker, success: bool):
    """Save publish report to the configured path.
    
    Args:
        pyblish_context: The pyblish context.
        report_maker: The PublishReportMaker instance.
        success: Whether the publish succeeded. When report path is a 
            directory, reports are automatically organized into 'success/' 
            or 'failed/' subdirectories.
    """
    report_path = os.environ.get("PUBLISH_REPORT_PATH")
    if not report_path or report_maker is None:
        return

    report_data = report_maker.get_report(pyblish_context)
    report_path_obj = Path(report_path)
    
    if report_path_obj.is_dir():
        # Auto-organize into success/failed subdirectories
        status_subdir = "success" if success else "failed"
        report_dir = report_path_obj / status_subdir
        workfile_path = os.environ.get("PUBLISH_WORKFILE", "")
        report_path_obj = report_dir / f"{Path(workfile_path).stem}.json"
    else:
        report_dir = report_path_obj.parent
        
    report_dir.mkdir(parents=True, exist_ok=True)
    with report_path_obj.open("w") as stream:
        json.dump(report_data, stream, indent=2)

    print(f"Publish report saved to: {report_path_obj}")


if __name__ == "__main__":
    print(f"Starting publish script..")
    main()
