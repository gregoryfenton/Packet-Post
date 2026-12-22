# B2F vendor adjustments

The vendored wl2k-go v1.0.3 copy skips empty control lines while waiting for a proposal answer, reports the actual unexpected line, and trims NUL padding from control lines. These changes accommodate terminal links that insert CR/LF or NUL padding. Reapply them after regenerating `vendor`.

The Packet Post helper can record a bounded list of B2F control lines when terminal debug output is enabled. Message payloads and login credentials are excluded.
