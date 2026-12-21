import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain_mcp_adapters.client import MultiServerMCPClient


async def main():
    current_dir=Path(__file__).resolve().parent
    env_path=current_dir/".env"
    server_path=str(current_dir/"mcp_simple_agent.py")

    load_dotenv(dotenv_path=env_path)
    print("Key found:", bool(os.getenv("GROQ_API_KEY")))

    client=MultiServerMCPClient(
        {
            "first": {
                "command": sys.executable,
                "args": [server_path],
                "transport": "stdio",
            }
        }
    )

    tools=await client.get_tools()
    print(f"Found {len(tools)} tools")
    for t in tools:
        print(f"{t.name}: {t.description[:60]}")
    print()

    model=init_chat_model("groq:openai/gpt-oss-120b")
    agent=create_agent(model, tools)

    result=await agent.ainvoke(
        {"messages": [("user", "What is 3/6 and 6/3? Which one is greater?")]}
    )

    step=1
    for msg in result["messages"]:
        if msg.type=="human":
            print(f"{step}. User asked:")
            print(f"{msg.content}")
            step+=1
        elif msg.type=="ai" and getattr(msg, "tool_calls", None):
            for tool_call in msg.tool_calls:
                tool_name=tool_call["name"]
                tool_args=tool_call["args"]
                print(f"{step}. Agent decision")
                print(f"I need to use the tool: {tool_name}")
                print(f"Tool input: {tool_args}")
                step += 1
        elif msg.type=="tool":
            print(f"{step}. Tool observation:")
            print(f"Tool returned: {msg.content}")
            step+=1
        elif msg.type=="ai" and msg.content:
            print(f"{step}. Final answer")
            print(f"{msg.content}")
            step+=1
    print("="*60)


if __name__=="__main__":
    asyncio.run(main())
