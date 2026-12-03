"""The path from an app's model to an in-process command.

Read ``call_command`` first.
"""

from collections.abc import Mapping
from dataclasses import asdict, dataclass

from fastmcp import Client, FastMCP

from neurokit.answer import Done, Fail
from neurokit.app.approvals import Asker, build_elicitation_handler
from neurokit.context import WayIn

# The key of the Request in each tool call's meta.
REQUEST_META_KEY = "neurokit/request"


@dataclass(frozen=True)
class Request:
    """Who asked for a command, through which platform and way in.

    Build it only from trusted code, such as the platform's sender
    lookup, never from model text.
    """

    person: str
    app: str
    platform: str
    conversation: str
    way_in: WayIn


async def call_command(
    command: str,
    args: Mapping[str, object],
    ctx: Request,
    asker: Asker | None,
    *,
    server: FastMCP,
) -> object:
    """Runs one command for ctx's person through server, or raises Fail.

    server is what ``build_server`` returns. The call goes over FastMCP's
    in-memory transport, with ctx in its meta. A command marked for
    approval asks ctx's person through asker before it runs. A mutating
    command's result comes back as Done.
    """
    if await server.get_tool(command) is None:
        raise Fail("invalid-request", "There is no command by that name.")
    handler = build_elicitation_handler(
        asker, person=ctx.person, command=command
    )
    async with Client(server, elicitation_handler=handler) as client:
        result = await client.call_tool(
            command,
            dict(args),
            meta={REQUEST_META_KEY: asdict(ctx)},
            raise_on_error=False,
        )
    content = result.structured_content or {}
    if result.is_error:
        raise _to_fail(result.content, content)
    if "write" in content:
        return Done(content["result"], write=content["write"])
    return content["result"]


def _to_fail(blocks: list, content: Mapping[str, object]) -> Fail:
    """Returns the Fail that an error result from the server stands for.

    An error without a code comes from FastMCP, such as for an exception
    the tool body did not catch, and becomes unexpected.
    """
    if "code" not in content:
        return Fail("unexpected", "The command could not be run.")
    message = blocks[0].text if blocks else ""
    return Fail(content["code"], message, write=content["write"])
