"""Entry point for Cuba-Exec MCP server."""

from cuba_exec.server import mcp


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
