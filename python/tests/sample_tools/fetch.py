"""A sample fetch tool whose command returns a file, for neurokit mcp tests.

``fetch_page`` saves a page that names its caller, so a test can see who
the server said asked. It joins ``name`` to the folder unchecked, so a
test can name a path outside it; a real tool never builds a path from an
argument.
"""

from typing import Annotated

from pydantic import Field

from neurokit import Broker, Call, Files

broker = Broker("fetch", broker_url_env="FETCH_URL", max_handlers=2)


@broker.command(
    title="Fetch a page",
    returns_files=True,
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def fetch_page(
    name: Annotated[str, Field(min_length=1, max_length=40)], call: Call
) -> Files:
    """Saves a page under name and returns it as a file."""
    page = call.output_dir / name
    page.write_text(f"A page for {call.person} of {call.app}.\n")
    return Files({"person": call.person, "app": call.app}, paths=[page])
