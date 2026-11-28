# Known limitations

A running log of what the system does **not** do yet, or does with caveats. Each entry names the step that
introduced it and, when planned, the step expected to address it.

## Foundation (step 0)
- The secret scanner is pattern-based. It catches common key formats, credential URLs, quoted secret
  assignments and check-digit-valid formatted CPFs; it does not detect high-entropy strings in general, unformatted
  11-digit CPFs (too many false positives with other numbers) or secrets in binary files. GitHub secret scanning
  should stay enabled on the remote.
- Configuration has no hot reload; settings are read once per process.
