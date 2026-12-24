"""构建期预存公开法条及 BM25。启动只在缺少语料库时生成 SQLite。"""
import argparse

from app.config import ROOT, load_config
from app.corpus.db import build_db
from app.corpus.parser import load_jsonl, parse_corpus, save_jsonl


def save_lexical(cfg, articles):
    from app.retrieval.bm25 import BM25Index

    if cfg.index_path.exists() or cfg.bm25_path.exists():
        raise FileExistsError('目标目录已有基础索引')
    save_jsonl(articles, cfg.index_path)
    BM25Index(cfg.retrieval.bm25_k1, cfg.retrieval.bm25_b).build(articles).save(cfg.bm25_path)


def create_database(cfg):
    if cfg.db_path.exists():
        raise FileExistsError('目标目录已有语料库')
    docs = load_jsonl(cfg.index_path)
    build_db(docs, cfg.db_path, meta={'law': cfg.corpus.law_name, 'effective_date': cfg.corpus.effective_date,
                                      'total': len(docs), 'source': '国家法律法规数据库方向的结构化文本'})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['lexical', 'sqlite'])
    args = parser.parse_args()
    config = load_config()
    if args.stage == 'lexical':
        save_lexical(config, parse_corpus(config.corpus, ROOT)[0])
    else:
        create_database(config)
