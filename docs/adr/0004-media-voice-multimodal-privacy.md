# ADR 0004 — Media, voice, and multimodal privacy

Status: accepted  
Date: 2026-07-14

## Context

The product needs pronunciation and gesture learning, but the sources do not include a licensed media corpus. Capture creates sensitive biometric and learner data. Browser speech services may be remote or unavailable.

## Decision

Make text/keyboard a complete path. Address stored artifacts by SHA-256 and require license, source, consent, retention, derivation, and availability metadata. Keep raw media, derived features, annotations, and claims distinct. Require explicit capture, show active recording state, and retain nothing by default. Capability-detect browser voice/media APIs and label their runtime truth without implying local processing. Use video before optional pose extraction.

## Consequences

The prototype is useful without microphones, cameras, or redistributable media. Rich pronunciation/gesture scoring remains a candidate capability until licensed material and validated methods exist.
