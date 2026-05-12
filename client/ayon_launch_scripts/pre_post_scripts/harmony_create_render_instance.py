"""Ensure one Harmony render instance exists before publish."""

from ayon_core.host import IPublishHost
from ayon_core.pipeline import registered_host
from ayon_core.pipeline.create import CreateContext


RENDER_CREATOR_IDENTIFIER = "io.ayon.creators.harmony.render"


def _is_render_instance(instance):
    creator_identifier = getattr(instance, "creator_identifier", None)
    if creator_identifier is None:
        creator_identifier = instance.get("creator_identifier")
    product_type = instance.get("productType") or instance.get("family")
    return (
        creator_identifier == RENDER_CREATOR_IDENTIFIER
        or product_type == "render"
    )


def main():
    host = registered_host()
    if not isinstance(host, IPublishHost):
        raise NotImplementedError(
            "Host does not support the new publisher API."
        )

    create_context = CreateContext(host)

    if any(_is_render_instance(instance) for instance in create_context.instances):
        print("Render instance already exists, skipping creation.")
        return

    create_context.create(
        creator_identifier=RENDER_CREATOR_IDENTIFIER,
        variant="Main",
        pre_create_data={},
    )
    create_context.save_changes()
    print("Created Harmony render instance.")


if __name__ == "__main__":
    main()
