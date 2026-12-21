from mcp.server.fastmcp import FastMCP

# Create the MCP server
mcp=FastMCP("First")

@mcp.tool()
def divide(a: float, b: float)->float|str:
    """Divide the first number by the second. Returns an error message if dividing by zero."""
    if b==0:
        return "Error: Cannot divide by zero"
    return a/b


@mcp.tool()
def compare(a: float, b: float)->float:
    """Compare the two given numbers. Return the number which is greater."""
    if a>=b:
        return a
    return b


if __name__=="__main__":
    mcp.run(transport="stdio")
