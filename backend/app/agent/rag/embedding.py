"""Embedding 服务（Qwen text-embedding-v4 via DashScope compatible API）。

embeddings 实例在模块加载时构造；OpenAIEmbeddings 是懒调用，
真正请求 API 在 embed_query/embed_documents 第一次执行时发生。
"""
from langchain_openai import OpenAIEmbeddings

from app.core.config import settings

API_KEY = settings.embedding_api_key or ""
BASE_URL = settings.embedding_base_url
MODEL_NAME = settings.embedding_model_name
VECTOR_DIM = settings.embedding_vector_dim

embeddings = OpenAIEmbeddings(
    api_key=API_KEY,
    base_url=BASE_URL,
    model=MODEL_NAME,
    check_embedding_ctx_length=False,
    dimensions=VECTOR_DIM,
    chunk_size=10,
)
