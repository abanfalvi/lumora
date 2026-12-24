# Create a Store to keep track of the pipeline progress

import os

from dotenv import load_dotenv
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres import PostgresStore

load_dotenv()

if (
    os.environ.get("LUMORA_MEMORY_STORE") == "memory"
):  # evals: nothing is kept, no database needed
    shared_memory_store = InMemoryStore()
else:
    _store_cm = PostgresStore.from_conn_string(os.environ["POSTGRES_URI"])
    shared_memory_store = _store_cm.__enter__()
    shared_memory_store.setup()
