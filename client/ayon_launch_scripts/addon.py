"""Launch scripts addon for AYON."""
import os
import sys
import runpy
import traceback

import ayon_api
from ayon_core.addon import click_wrap, AYONAddon, IPluginPaths
from ayon_core.addon import AddonsManager
from ayon_core.lib.events import emit_event
from ayon_core.lib.events import register_event_callback
from ayon_core.pipeline import Anatomy

from .host_helpers import get_connection_helper
from .lib import (
    find_app_variant,
    print_stdout_until_timeout,
    get_last_workfile_for_task,
)
from .run_script import (
    run_script as _run_script
)
from .version import __version__


class LaunchScriptsAddon(AYONAddon, IPluginPaths):
    label = "Publish Workfile"
    version = __version__
    name = "launch_scripts"

    def initialize(self, modules_settings):
        self.enabled = True

    def cli(self, click_group):
        click_group.add_command(cli_main.to_click_obj())

    def get_plugin_paths(self):
        """Implementation of IPluginPaths to get plugin paths."""
        current_dir = os.path.dirname(os.path.abspath(__file__))

        return {
            "actions": [os.path.join(current_dir,
                                     "plugins",
                                     "launcher_actions")],
        }

    def on_host_install(self, host, host_name, project_name):
        script_paths_str = os.environ.get("LAUNCH_SCRIPTS_SCRIPT_PATHS", "")
        if not script_paths_str:
            return

        script_paths = [
            path for path in script_paths_str.split(os.pathsep) if path.strip()
        ]
        if not script_paths:
            return

        def _on_application_launched(event=None):
            self._execute_scripts(host, script_paths)

        self._application_launched_callback = _on_application_launched
        register_event_callback("application.launched", _on_application_launched)

    def _execute_scripts(self, host, script_paths):
        script_error = None
        shutdown_error = None
        try:
            for script_path in script_paths:
                runpy.run_path(script_path, run_name="__main__")
        except Exception as exc:
            script_error = exc
            print(traceback.format_exc())

        helper = get_connection_helper(host)
        if helper:
            try:
                helper.close_application()
            except Exception as exc:
                shutdown_error = exc

            try:
                helper.force_exit()
            except Exception as exc:
                if shutdown_error is None:
                    shutdown_error = exc
        else:
            # Fallback: ask host bootstrapper to quit if no helper is available.
            try:
                emit_event("application.close")
            except Exception as exc:
                shutdown_error = exc

        exit_code = 1 if (script_error or shutdown_error) else 0
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(exit_code)


@click_wrap.group(LaunchScriptsAddon.name,
                  help="Publish Workfile cli commands.")
def cli_main():
    pass


@cli_main.command()
@click_wrap.option("-project", "--project_name",
                   required=True,
                   envvar="AYON_PROJECT_NAME",
                   help="Project name")
@click_wrap.option("-folder", "--folder_path",
                   required=True,
                   envvar="AYON_FOLDER_PATH",
                   help="Folder path")
@click_wrap.option("-task", "--task_name",
                   required=True,
                   envvar="AYON_TASK_NAME",
                   help="Task name")
@click_wrap.option("-path", "--filepath",
                   required=True,
                   help="Absolute filepath to workfile to publish")
@click_wrap.option("-app", "--app_name",
                   envvar="AYON_APP_NAME",
                   required=True,
                   help="App name, specific variant 'maya/2023' or just 'maya' to "
                        "take latest found variant for which current machine has "
                        "an existing executable.")
def run_script(project_name,
               folder_path,
               task_name,
               filepath,
               app_name,
               timeout=None):
    app_name = find_app_variant(app_name)
    # Set AYON context environment variables
    env = os.environ.copy()
    env["AYON_PROJECT_NAME"] = project_name
    env["AYON_FOLDER_PATH"] = folder_path
    env["AYON_TASK_NAME"] = task_name
    
    launched_app = _run_script(
        project_name=project_name,
        folder_path=folder_path,
        task_name=task_name,
        app_name=app_name,
        script_path=filepath,
        env=env
    )

    print_stdout_until_timeout(launched_app, timeout, app_name)

    launched_app.wait()  # ensure we wait so that we can get the return code
    print(f"Application shut down with returncode: {launched_app.returncode}")
    sys.exit(launched_app.returncode)  # Transfer the error code


@cli_main.command()
@click_wrap.option("-project", "--project_name",
                   required=True,
                   envvar="AYON_PROJECT_NAME",
                   help="Project name")
@click_wrap.option("-folder", "--folder_path",
                   required=True,
                   envvar="AYON_FOLDER_PATH",
                   help="Folder path")
@click_wrap.option("-task", "--task_name",
                   required=True,
                   envvar="AYON_TASK_NAME",
                   help="Task name")
@click_wrap.option("-path", "--filepath",
                   required=False,
                   help="Optional absolute filepath override to workfile")
@click_wrap.option("-app", "--app_name",
                   envvar="AYON_APP_NAME",
                   required=True,
                   help="App name, specific variant 'maya/2023' or just 'maya'"
                        " to take latest found variant for which current"
                        " machine has an existing executable.")
@click_wrap.option("-prework", "--pre_workfile_script",
                   multiple=True,
                   help="Pre process script path before workfile open")
@click_wrap.option("-pre", "--pre_publish_script",
                   multiple=True,
                   help="Pre process script path")
@click_wrap.option("-post", "--post_publish_script",
                   multiple=True,
                   help="Post process script path")
@click_wrap.option("-c", "--comment",
                   help="Publish comment")
@click_wrap.option("-r", "--report-path",
                   help=(
                    "Path to save publish report JSON. "
                    "Directory: organized under 'success/' or 'failed/'."))
@click_wrap.option(
    "--start-last-workfile",
    is_flag=True,
    help=(
        "Whether the launcher should open the task's last workfile via "
        "standard startup flow. Obliterted if a filepath is provided."
    ),
)
def publish(project_name,
            folder_path,
            task_name,
            filepath=None,
            app_name=None,
            pre_workfile_script=None,
            pre_publish_script=None,
            post_publish_script=None,
            comment=None,
            timeout=None,
            report_path=None,
            start_last_workfile=False):
    """Publish a workfile standalone for a host."""

    # The entry point should be a script that opens the workfile since the
    # `run_script` interface doesn't have an "open with file" argument due to
    # some hosts triggering scripts before opening the file or not allowing
    # both scripts to run and a file to open. As such, the best entry point
    # is to just open in the host instead and allow the script itself to open
    # a file.

    normalized_folder_path = folder_path.rstrip("/") or "/"
    print(
        f"Using context {project_name} > {normalized_folder_path} > {task_name}"
    )
    app_name = find_app_variant(app_name)
    host_name = app_name.split("/", 1)[0]

    resolved_filepath = filepath
    resolution_mode = "override"
    if resolved_filepath:
        if not os.path.exists(resolved_filepath):
            raise RuntimeError(f"Filepath does not exist: {resolved_filepath}")
    else:
        extensions = None
        host_addon = AddonsManager().get_host_addon(host_name)
        if host_addon:
            extensions = host_addon.get_workfile_extensions()
        resolved_filepath, _version = get_last_workfile_for_task(
            project_name=project_name,
            folder_path=normalized_folder_path,
            task_name=task_name,
            host_name=host_name,
            extensions=extensions,
        )
        if resolved_filepath:
            resolution_mode = "resolved last local workfile"
        else:
            best_api_candidate = None
            try:
                folder_entity = ayon_api.get_folder_by_path(
                    project_name,
                    normalized_folder_path,
                    fields={"id", "path"},
                )
                if folder_entity:
                    task_entity = ayon_api.get_task_by_name(
                        project_name,
                        folder_entity["id"],
                        task_name,
                        fields={"id", "name"},
                    )
                    if task_entity:
                        anatomy = Anatomy(project_name)
                        workfile_entities = list(ayon_api.get_workfiles_info(
                            project_name,
                            task_ids={task_entity["id"]},
                            fields={"id", "path", "data"},
                        ))
                        workfile_entities = sorted(
                            workfile_entities,
                            key=lambda item: (
                                (item.get("data") or {}).get("version") or 0
                            ),
                            reverse=True
                        )
                        for item in workfile_entities:
                            rootless_path = item.get("path")
                            path = None
                            exists = False
                            if rootless_path:
                                try:
                                    path = anatomy.fill_root(rootless_path)
                                    exists = os.path.exists(path)
                                except Exception:
                                    path = None
                            if best_api_candidate is None and exists:
                                best_api_candidate = path
            except Exception:
                pass
            if best_api_candidate:
                resolved_filepath = best_api_candidate
                resolution_mode = "resolved from ayon workfile entities"
            else:
                resolved_filepath = None
                resolution_mode = "launcher hook resolution"

        if resolved_filepath and not os.path.exists(resolved_filepath):
            raise RuntimeError(
                "Resolved workfile path does not exist on disk: "
                f"{resolved_filepath}"
            )

    print(f"Publishing workfile ({resolution_mode}): {resolved_filepath}")

    # Pass specific arguments to the publish script using environment variables
    env = os.environ.copy()
    # Set AYON context environment variables
    env["AYON_PROJECT_NAME"] = project_name
    env["AYON_FOLDER_PATH"] = normalized_folder_path
    env["AYON_TASK_NAME"] = task_name
    if resolved_filepath:
        env["PUBLISH_WORKFILE"] = resolved_filepath

    # Process scripts input arguments
    for key, scripts in {
        "PUBLISH_PRE_WORKFILE_SCRIPTS": pre_workfile_script,
        "PUBLISH_PRE_SCRIPTS": pre_publish_script,
        "PUBLISH_POST_SCRIPTS": post_publish_script,
    }.items():
        script_paths = []
        for script in scripts:
            # Allow referring to locally embedded scripts with just their
            # names like e.g. `update_all_containers`
            if not os.path.isabs(script) and not script.endswith(".py"):
                script_path = os.path.join(os.path.dirname(__file__),
                                           "pre_post_scripts",
                                           f"{script}.py")
                print(f"Resolving script '{script}' as {script_path}")
                if not os.path.isfile(script_path):
                    raise FileNotFoundError(f"Script not found: {script_path}")
            else:
                script_path = script
            script_paths.append(script_path)
        env[key] = os.pathsep.join(script_paths)

    if comment:
        env["PUBLISH_COMMENT"] = comment
    if report_path:
        env["PUBLISH_REPORT_PATH"] = report_path

    script_path = os.path.join(os.path.dirname(__file__),
                               "scripts",
                               "publish_script.py")

    launched_app = _run_script(
        project_name=project_name,
        folder_path=folder_path,
        task_name=task_name,
        app_name=app_name,
        script_path=script_path,
        start_last_workfile=(
            filepath is None and start_last_workfile
        ),
        env=env
    )

    print_stdout_until_timeout(launched_app, timeout, app_name)

    launched_app.wait()  # ensure we wait so that we can get the return code
    print(f"Application shut down with returncode: {launched_app.returncode}")
    sys.exit(launched_app.returncode)  # Transfer the error code
