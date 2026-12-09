# 待办清单

按「需要外部服务 / 纯本地」分开。完成一项就删掉，别让清单变成愿望列表。

服务端功能放这里；板端（运行时、硬件、ToF、跟随）在
`xgoduck_runtime_arduino/docs/backlog.md`。

## 纯本地（不引入新服务）

- [ ] **轻量知识库检索插件（SQLite FTS5）**（2026-12-09 决定走这条）
  - 背景：仓库里**文档型知识库只有 RAGFlow 一个实现** ——
    `ModelProviderServiceImpl` 把 providerCode 硬编码成 `ragflow`，
    插件也只有 `search_from_ragflow.py`。RAGFlow 最低要吃 4G 内存，
    NAS 现在只剩 4G 可用（`xiaozhi-server` 自己占 3G），装不下。
  - 目标：本地、零新服务、关键词检索；够用就停，不追求语义检索。
  - 做法：
    - 新插件 `plugins_func/functions/search_knowledge.py`，仿
      `search_from_ragflow` 注册 `search_knowledge(question)`（`ToolType.SYSTEM_CTL`）
    - SQLite 表 `knowledge(id, question, answer, tags, updated_at)` + FTS5 索引，
      库文件跟提醒一样放 `data/chat_memory.db` 或独立 `data/knowledge.db`
    - 中文检索：问题先按 2-gram 切词再 `AND` 匹配，取 top 3 拼成一段交给 LLM；
      没命中就返回空，让模型直说「不知道」，不要编
    - 导入：先做脚本 `tools/knowledge_import.py`（CSV / Markdown），不做智控台 UI
  - 边界：不做向量检索、不做 PDF 解析、不做多租户
  - 验收：问「小鸭多高」能命中参数条目；问库里没有的内容，回答不编造
  - 升级条件：文档量到几百页、或需要语义召回，再评估 RAGFlow（那时得先解决内存）

## 需要外部服务

（暂无）

## 附：注入知识的几种机制（别重复调研）

| 机制 | 位置 | 定位 | 适合 |
|---|---|---|---|
| 上下文源 | `core/utils/context_provider.py` | 唤醒时拉 HTTP，强制注入 system prompt | 实时状态：天气、库存、待办 |
| PowerMem | `core/providers/memory/powermem/` | 本地长期记忆 + 用户画像 + 向量检索 | 记住人，不是文档 |
| mem_rag_history | `core/providers/memory/mem_rag_history/` | 对聊天历史做检索（当前在用） | 回忆「上次聊了什么」 |
| web_search | `plugins_func/functions/web_search.py` | 联网搜索 | 公开知识 |
| MCP 接入点 | `app.py` 的 `mcp_endpoint` | 挂外部 MCP 服务当工具 | 已有现成 MCP 知识服务 |
| 智能体 prompt | 智控台角色配置 | 直接写进系统提示 | 几条事实 |
| RAGFlow | `search_from_ragflow.py` | 文档知识库，需外部服务 | 大量文档、PDF、语义检索 |
