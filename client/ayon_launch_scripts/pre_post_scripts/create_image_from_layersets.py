"""Create image instances from all layer sets except GUIDES."""
import time

from ayon_photoshop.api.launch_logic import stub, ConnectionNotEstablishedYet
from ayon_core.pipeline import registered_host
from ayon_core.pipeline.create import CreateContext


def _await_connection(timeout=10):
    """Wait for Photoshop WebSocket connection (e.g. after saveAs may disrupt it)."""
    start = time.monotonic()
    while (time.monotonic() - start) < timeout:
        try:
            s = stub()
            if s:
                return s
        except ConnectionNotEstablishedYet:
            pass
        time.sleep(0.5)
    return None


def main():
    host = registered_host()
    ps_stub = _await_connection()
    if not ps_stub:
        print("Connection not available; skipping layer-set instance creation.")
        return

    # Get all layers
    all_layers = ps_stub.get_layers()

    # Create context for instance creation (reset=True by default loads creators)
    create_context = CreateContext(host)

    # Create image instance using the ImageCreator
    ps_stub.select_layers(all_layers)
    create_context.create(
        creator_identifier="image",
        variant="Main",
        pre_create_data={
            "use_selection": True,
            "create_multiple": False,
            "use_layer_name": False,
            "mark_for_review": False
        }
    )   

    # Save changes
    create_context.save_changes()
    print("Image instances created successfully")


if __name__ == "__main__":
    main()
