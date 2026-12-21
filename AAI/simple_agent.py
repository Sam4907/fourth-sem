from langchain.chat_models import init_chat_model
from langchain.agents import create_agent
from langchain_core.tools import tool

import os
from pathlib import Path
from dotenv import load_dotenv

script_dir=Path(__file__).resolve().parent
env_path=script_dir/".env"
'''
print("Curr working dir: ", os.getcwd())
print("Script dir: ", script_dir)
print("Using .env from: ", env_path)
'''

load_dotenv(dotenv_path=env_path)

#initialising the model
model=init_chat_model("groq:openai/gpt-oss-120b")

#defining the tools
@tool
def divide(a: float, b: float)->float:
    """Divide the first number by the second. Returns error if dividing by zero"""
    if b==0:
        return "Error: Cannot divide by zero"
    return a/b

@tool
def compare(a: float, b: float)->float:
    """Compare the two given numbers. Return the number which is greater"""
    if a>=b:
        return a
    return b

#creating the model
agent=create_agent(model, [divide, compare])

#running the model
result=agent.invoke({"messages":[
    ("user", "What is 3/4 and 2/3? Which one is greater?")
]})
step=1
for msg in result["messages"]:
    if msg.type=="human":
        print(f"{step}. User asked: ")
        print(f"{msg.content}")
        step+=1
    elif msg.type=="ai" and getattr(msg, "tool_calls", None):
        for tool_call in msg.tool_calls:
            tool_name=tool_call["name"]
            tool_args=tool_call["args"]
            print(f"{step}. Agent decision")
            print(f"I need to use the tool: {tool_name}")
            print(f"Tool inpout: {tool_args}")
            step+=1
    elif msg.type=="tool":
        print(f"{step}. tool observation: ")
        print(f"Tool returned: {msg.content}")
        step+=1
    elif msg.type=="ai" and msg.content:
        print(f"{step} Final answer")
        print(f"{msg.content}")
        step+=1
print("="*60)