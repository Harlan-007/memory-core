# -*- coding: utf-8 -*-
"""memory-core FastAPI 应用单例（main.py 与 core/governance.py 共用，避免循环依赖）"""
from fastapi import FastAPI

app = FastAPI(title="memory-core", version="0.1.0")
