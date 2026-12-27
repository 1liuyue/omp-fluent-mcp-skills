"""Measure the worker tree and separately hosted Windows Fluent MPI ranks."""
from __future__ import annotations

import os
from pathlib import Path
import re

import psutil


def _detached_ranks(root, workers, candidates):
    """Hydra can outlive the launcher. Require a matching live host in this run."""
    work = Path(root).absolute() / "_fluent_cwd"
    if not work.is_dir():
        return
    hosts = {}
    for proc in workers:
        try:
            match = re.fullmatch(r"fl([0-9]+)\.exe", proc.name().lower())
            if not match or Path(proc.cwd()) != work:
                continue
            directory = Path(proc.exe()).parent
            if not directory.name.lower().endswith("_host"):
                continue
            node = directory.with_name(directory.name[:-5] + "_node") / ("fl_mpi" + match[1] + ".exe")
            hosts[node] = proc.create_time()
        except psutil.NoSuchProcess:
            continue
    if not hosts:
        return
    for rank in candidates():
        same_run = False
        try:
            if not re.fullmatch(r"fl_mpi[0-9]+\.exe", rank.name().lower()):
                continue
            binary = Path(rank.exe())
            if binary not in hosts or rank.create_time() < hosts[binary] or Path(rank.cwd()) != work:
                continue
            same_run = True
            proxy = rank.parent()
            if (proxy is None or proxy.name().lower() != "hydra_pmi_proxy.exe"
                    or proxy.create_time() < hosts[binary] or Path(proxy.cwd()) != work):
                continue
            yield proxy
            yield rank
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            # Other users' processes may be hidden. Never ignore a known
            # same-directory solver process after it has been identified.
            if same_run:
                raise


def worker_memory(root, owner, *, windows=None):
    """Count each process once. This measurement grants no process-control rights."""
    workers = [owner, *owner.children(recursive=True)]
    tree, detached = {}, {}
    if windows is None:
        windows = os.name == "nt"
    for table, processes in ((tree, workers),
                             (detached, _detached_ranks(root, workers, psutil.process_iter) if windows else ())):
        for proc in processes:
            if proc.pid in tree or proc.pid in detached:
                continue
            try:
                table[proc.pid] = proc.memory_info().rss
            except psutil.NoSuchProcess:
                continue
    tree_bytes, extra = sum(tree.values()), sum(detached.values())
    return dict(tree_processes=len(tree), tree_rss_bytes=tree_bytes,
                detached_processes=len(detached), detached_rss_bytes=extra, rss_bytes=tree_bytes+extra)
