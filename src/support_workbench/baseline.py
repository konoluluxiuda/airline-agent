"""Fixed search -> generate control contract, not an Agent.

Inject the SAME authorized retriever and model gateway as the eventual Agent.
This module contains no production model or retrieval adapter.
"""
def fixed_rag(question,version,search,generate):
 evidence=search(query=question,version=version)
 return generate({'question':question,'version':version,'evidence':evidence})
