# Hapa Language Wiktextract build inputs

This source package preserves the two local build patches, dependency locks,
and upstream-source notices from Language integration `7d2eae1`. See the
native toolchain README and closed inventory for the exact upstream archives,
Scribunto revision, Python runtime and fixture requirements.

Use the locks to identify inputs for a separately authorized build. The
package omits the native executable, wheels, source archives, corpus files
and operational receipts. It cannot satisfy the native closed-inventory
check on its own, and it does not establish production extractor readiness.
