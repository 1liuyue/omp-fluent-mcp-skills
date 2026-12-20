---
id: omp-public/pitfalls/PF-TRANSCRIPT-GBK
kind: pitfall
title: PF-TRANSCRIPT-GBK
stage:
- L3
- L4
tags:
- pitfall
- io
summary: Windows Fluent transcripts are GBK-encoded; reading as UTF-8 corrupts Chinese
  status lines.
applies_to:
- windows
severity: minor
symptom_patterns:
- UnicodeDecodeError.*utf-8
code_patterns: []
auto_action: decode_transcript_gbk
---

## Symptom

Windows Fluent transcripts are GBK-encoded; reading as UTF-8 corrupts Chinese status lines.

## Verified Fix

Decode Fluent transcript files with encoding='gbk' (errors='replace').
