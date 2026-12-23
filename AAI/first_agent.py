import os
from dotenv import load_dotenv
from openai import AsyncOpenAI
from agents import Agent, Runner, OpenAIChatCompletionsModel, set_tracing_disabled

load_dotenv()
set_tracing_disabled(True)  

groq_client=AsyncOpenAI(
    api_key=os.environ["GROQ_API_KEY"],
    base_url="https://api.groq.com/openai/v1",
)

agent = Agent(
    name="History Tutor",
    instructions="You are a friendly history tutor...",
    model=OpenAIChatCompletionsModel(
        model="openai/gpt-oss-120b",
        openai_client=groq_client,
    ),
)


print("--- Question 1 ---")
result=Runner.run_sync(agent, "Who was the first president of the United States?")
print(result.final_output)
print()
