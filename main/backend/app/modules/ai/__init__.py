"""AI-CORE: LLM provider layer, RAG knowledge base, Text-to-SQL (NLQ) and chat sessions.

Public Python APIs for the Copilot / Agents streams:

    from app.modules.ai.llm import get_provider                      # provider-neutral LLM (never required)
    from app.modules.ai.rag.service import search_kb, search_chat_docs, retrieve   # RAG with citations
    from app.modules.ai.nlq.service import answer                    # Text-to-SQL: answer(db, user, question, session_id)
    from app.modules.ai.chat import store as chat_store              # sessions / messages
"""
