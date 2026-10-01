# 本地知识检索 V1 设计

## 目标

让一个每天持续增加、主题完全不固定的 Markdown 知识库，在不维护分类 Metadata 的前提下，仍然可以通过自然语言快速找回。

设计重点不是“把知识分好类”，而是“即使用户只记得一部分词、一个模糊意思、一个标题碎片，也尽可能召回正确原文”。

## 不做什么

- 不要求 domain/topic/use_case 等人工 Metadata。
- 不要求先进入某个分类页才能搜索。
- 不把 SQLite 当成知识真相来源。
- 不把所有原文直接塞进一次 LLM 上下文。
- 不让向量搜索替代精确搜索。
- 不把不同检索器的原始 score 直接相加。

## 五层能力

### 1. DevSpace 精确搜索

用途：标题、文件名、专有名词、数字、代码、公式和明确原词。

优点：确定性高，适合“我知道它大概叫什么”。

### 2. FTS5 / BM25

用途：用户记得几个关键词，但不知道文件位置。

数据来源：Markdown chunk。

### 3. FTS5 trigram

用途：
- 中文子串；
- 短语局部匹配；
- Whisper / ASR 有轻微错字时的补救；
- 词边界不稳定的文本。

### 4. Semantic Vector Search

当前暂不接入。

现阶段不建立 benchmark 题库，也不为语义检索预先维护测试集。只有未来确实发现“理解用户意图 + 查询扩展 + exact/BM25/trigram + LLM rerank”仍无法满足实际搜索需求时，再单独评估是否需要 embedding。

### 5. LLM Rerank

用途：把搜索器找出的宽候选收窄成真正回答用户问题的少数结果。

LLM rerank 不负责扫全库，而负责判断 20～40 个候选的语义相关性。

## 数据流

```text
Markdown source
   ↓ incremental index
documents / chunks
   ├─ FTS5 unicode61
   └─ FTS5 trigram

query
   ↓ 先由 LLM 理解真实检索意图
   ├─ DevSpace exact
   ├─ BM25
   ├─ trigram
   └─ semantic（可用时）
          ↓
     chunk-level RRF
          ↓
  document support aggregation
          ↓
      Top 20～40
          ↓
      LLM rerank
          ↓
      Top 5～10
          ↓
   DevSpace read source
```

## 为什么使用 RRF

BM25、trigram、cosine similarity 的原始分数不在同一尺度上。

RRF 只依赖“每一路排第几”，适合先把异构检索器融合成统一 chunk 候选；随后再把同文档最强的 1～3 个 chunk 按递减权重聚合，得到最终文档候选。

默认公式：

```text
RRF(d) = Σ 1 / (k + rank_i(d))
```

V1 使用 k=60。

## Chunk 策略

不做 AI 分类，只做机械切块：

1. 去掉 frontmatter；
2. Markdown 标题作为当前 heading；
3. 聚合正文到目标大小；
4. 长段落按字符切；
5. 相邻块少量 overlap；
6. 每块带 filename + heading 作为搜索上下文。

目标不是生成“完美知识点”，而是让搜索命中后可以回到真实原文。

## 增量更新

索引记录：
- relative path
- mtime_ns
- size
- sha256

运行时：
- 未变化：跳过；
- 新增：建立 chunk + FTS；
- 修改：删除旧 chunk 后重建；
- 删除：清理旧记录。

索引可以随时删除并从 Markdown 重建。

## V1 与 V2 边界

V1：
- incremental index
- FTS5 BM25
- trigram
- RRF
- query expansion protocol
- LLM rerank protocol
- source readback

V2（仅在未来确有需要时）：
- semantic backend
- 将 semantic rank 接入 RRF

当前不预建 benchmark，也不把语义检索作为必做项。优先依赖模型对每次用户问题的即时理解来决定怎么搜。
