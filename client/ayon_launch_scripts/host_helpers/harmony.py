import time

from . import HostConnectionHelper, register_helper


@register_helper
class HarmonyConnectionHelper(HostConnectionHelper):
    host_name = "harmony"

    @staticmethod
    def _get_server():
        from ayon_harmony.api.lib import ProcessContext

        return ProcessContext.server

    def await_connection(
        self,
        timeout=30,
        required_consecutive=3,
        stabilization_delay=1.0,
    ):
        start = time.monotonic()
        consecutive_success = 0

        while (time.monotonic() - start) < timeout:
            server = self._get_server()
            if server and server.connection:
                try:
                    result = server.send({"function": "scene.currentScene"})
                    if result is not None:
                        consecutive_success += 1
                        if consecutive_success >= required_consecutive:
                            time.sleep(stabilization_delay)
                            server.send({"function": "scene.currentScene"})
                            return
                        time.sleep(0.3)
                        continue
                except Exception:
                    pass

            consecutive_success = 0
            time.sleep(0.5)

        raise RuntimeError("Timed out waiting for stable Harmony TCP connection")

    def is_connected(self) -> bool:
        try:
            server = self._get_server()
            if server and server.connection:
                result = server.send({"function": "scene.currentScene"})
                return result is not None
        except Exception:
            pass
        return False

    def stabilize_after_operation(self, operation: str, delay: float = 2.0):
        time.sleep(delay)
        self.await_connection(required_consecutive=2, stabilization_delay=0.5)

    def revert_on_failure(self):
        return

    def close_application(self):
        from ayon_harmony.api.lib import ProcessContext

        if ProcessContext.process and ProcessContext.process.poll() is None:
            ProcessContext.process.terminate()
            try:
                ProcessContext.process.wait(timeout=10)
            except Exception:
                ProcessContext.process.kill()

        if ProcessContext.server:
            try:
                ProcessContext.server.stop()
            except Exception:
                pass

    def force_exit(self):
        from ayon_core.lib.events import emit_event

        emit_event("application.close")
