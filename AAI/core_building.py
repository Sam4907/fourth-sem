import warnings
warnings.filterwarnings("ignore", category=UserWarning)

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
#print("Key found: ", bool(os.getenv("API_KEY")))

from langchain.chat_models import init_chat_model

model=init_chat_model("groq:openai/gpt-oss-120b")
'''
response=model.invoke("What is LangChain in one sentence?")
print("Model Response:")
print(response.content)
print()
'''

from langchain_core.prompts import PromptTemplate, ChatPromptTemplate
simple_template=PromptTemplate(
    input_variables=["topic"], 
    template="Explain {topic} to a complete beginner in 2-3 sentences"
)

formatted=simple_template.format(topic="AI agents")
'''
print("Formatted prompt: ")
print(formatted)
print()
'''

chat_template=ChatPromptTemplate.from_messages([
    ("system", "You are a helpful coding tutor. Keep answers short and clear"), 
    ("human", "Explain {concept} with a simple Python example"),
])

messages=chat_template.format_messages(concept="docstrings")
print("Chat messages: ")
for msg in messages:
    print(f"   [{msg.type}]: {msg.content[:80]}...")
print()

from langchain_core.output_parsers import StrOutputParser


'''
chain=chat_template|model|StrOutputParser()

result=chain.invoke({"concept": "docstrings"})
print("Chain output: ")
print(result)
print()
'''

from langchain_core.chat_history import InMemoryChatMessageHistory
from langchain_core.messages import HumanMessage, AIMessage

memory=InMemoryChatMessageHistory()
memory.add_message(HumanMessage(content="My name is Alex and I'm learning LangChain"))
memory.add_message(AIMessage(content="Nice to meet you, Alex! LangChain is a great choice."))
memory.add_message(HumanMessage(content="What tools should I learn first?"))
memory.add_message(AIMessage(content="Start with PromptTemplates and simple chains, then move to tools and agents"))

print("Memory contents: ")
for msg in memory.messages:
    print(f"    [{msg.type}]: {msg.content[:80]}...")
print()

chat_with_memory=ChatPromptTemplate.from_messages([
    ("system", "You are a helpful tutor. Use the conversation history to personalise your responses"),
    ("placeholder", "{history}"),
    ("human", "{question}"),
])
chain_with_memory=chat_with_memory|model|StrOutputParser()

result=chain_with_memory.invoke({
    "history": memory.messages, 
    "question": "What was my name again?"
})
'''
print("Memory-aware response: ")
print(result)
print()
'''