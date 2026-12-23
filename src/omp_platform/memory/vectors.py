"""Per-query, local sparse TF-IDF vector index over the *effective* card set.

SQLite keeps the postings in RAM. There is no global index, disk cache or external
encoder. Domain terms share dimensions across languages and informal phrasing.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import math
import re
import sqlite3
from typing import Iterable, TYPE_CHECKING

from .retrieval import normalize, _contains

if TYPE_CHECKING:
    from .store import MemoryCard

# Concept phrases describe vocabulary only. They never select a card or encode an action.
_TERMS = {
    "near_wall": ("y+", "yplus", "y plus", "wall spacing", "first cell", "first layer",
                  "近壁", "贴壁", "贴着管壁", "第一排格", "第一层网格", "首层", "壁面距离"),
    "cell_shape": ("网格质量", "正交质量", "网格畸变", "歪斜", "格子歪", "单元变形", "skewness", "distorted cells"),
    "mesh_readiness": ("网格放行", "网格验收", "网格合格", "网格达标", "转入求解", "进入求解", "开算",
                       "允许求解", "可以求解", "才能求解", "开始求解", "求解条件", "求解要求",
                       "开始算", "开始计算", "开始迭代",
                       "ready to solve", "mesh acceptance", "start solving"),
    "unstable": ("发散", "divergence", "diverging", "blew up", "blowing up", "数值跳", "越算越大",
                 "残差上升", "残差飙升", "残差反弹", "stagnation", "slow_convergence"),
    "conservation": ("质量守恒", "mass-balance", "质量不平衡", "进出不平衡", "流量对不上", "流量不相等", "mass imbalance"),
    "sampling": ("等面积", "同心圆环", "插探头", "测点半径", "布测点", "探头插深", "traverse", "sampling rings"),
    "acoustic": ("声道", "声束", "超声波", "acoustic path", "ultrasonic"),
    "quadrature": ("积分权重", "求积", "quadrature", "合成读数", "加权系数"),
    "tracing": ("示踪剂", "示踪气", "tracer gas", "gas tracer", "标记气", "指示气体", "追踪气体"),
    "mixing": ("充分混合", "混匀", "混合均匀", "浓度均匀", "well mixed", "uniform concentration"),
    "colour": ("色标", "颜色深浅", "颜色区间", "颜色上下限", "色条", "色阶", "color scale", "colour range", "colorbar"),
    "smoothing": ("平滑", "云图锯齿", "方块感", "马赛克", "阶梯感", "blocky", "smoothing"),
    "backflow": ("回流组分", "回流物种", "倒灌组分", "倒灌成分", "反向流入的成分", "backflow species"),
    "validation": ("无实测", "可信度", "没有实测", "缺乏实测", "没有现场数据", "no measurements", "credibility"),
}


def _encode(text: str) -> dict[str, float]:
    text = normalize(text)
    features = Counter(re.findall(r"[a-z][a-z0-9_+.-]+", text))
    for phrase in re.findall(r"[\u3400-\u9fff]{2,}", text):
        features.update(phrase[i:i + 2] for i in range(len(phrase) - 1))
    vector = {word: 1.0 + math.log(count) for word, count in features.items()}
    for topic, aliases in _TERMS.items():
        if any(_contains(text, alias) for alias in aliases):
            vector["@" + topic] = 9.0
    return vector


def vector_hits(text: str, cards: Iterable[MemoryCard]) -> dict[str, float]:
    """Exact cosine search via a sparse inverted index, after scope and stage filtering."""
    query = _encode(text)
    if not query:
        return {}
    docs = {c.id: _encode(" ".join((c.title, c.summary, *c.tags, *c.aliases))) for c in cards}
    if not docs:
        return {}
    counts = Counter(term for doc in docs.values() for term in doc)
    idf = {t: 1 + math.log((1 + len(docs)) / (1 + freq)) for t, freq in counts.items()}

    def normalized(vector):
        weights = {t: w * idf.get(t, 1.) for t, w in vector.items()}
        norm = math.sqrt(sum(x * x for x in weights.values()))
        return [(t, w / norm) for t, w in weights.items()] if norm else []

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("CREATE TABLE vectors(term TEXT, card TEXT, weight REAL, PRIMARY KEY(term, card)) WITHOUT ROWID")
        db.executemany("INSERT INTO vectors VALUES(?,?,?)", (
            (t, cid, w) for cid, doc in docs.items() for t, w in normalized(doc)
        ))
        db.execute("CREATE TABLE query(term TEXT PRIMARY KEY, weight REAL) WITHOUT ROWID")
        db.executemany("INSERT INTO query VALUES(?,?)", normalized(query))
        rows = db.execute("""
            SELECT card, SUM(v.weight * q.weight), COUNT(*), MAX(substr(v.term,1,1)='@')
            FROM vectors v JOIN query q USING(term) GROUP BY card
        """)
        # A single incidental character pair is insufficient for retrieval.
        return {cid: round(score, 6) for cid, score, overlap, topic in rows
                if (topic and score >= .14) or (overlap >= 3 and score >= .25)}
