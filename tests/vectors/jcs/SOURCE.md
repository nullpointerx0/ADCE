# JCS test data (RFC 8785)

Retrieved 2026-11-01. Not typed by hand: the tests read these files directly.

| File | Source |
|---|---|
| `rfc8785.txt` | https://www.rfc-editor.org/rfc/rfc8785.txt. The tests extract the section 3.2.2 input, the section 3.2.4 output bytes, and Appendix B's number table from this text |
| `portal/input/*.json`, `portal/output/*.json` | https://raw.githubusercontent.com/cyberphone/json-canonicalization/master/testdata/ — the development portal named in RFC 8785 Appendix I. Each output file is the canonical form of the input file of the same name |

The `portal/` files come from the json-canonicalization project and are under the Apache License 2.0 (`portal/LICENSE`). `rfc8785.txt` is an IETF document and carries its own copyright notice.
