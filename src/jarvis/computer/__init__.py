"""Optional control of an approved test machine through NVIDIA NOCA's controllers.

Hermes decides every step. JARVIS checks it, and NOCA's signed controllers on the target carry it out. No other
model is involved, and Hermes never sees the address, the certificate or the token of a machine.
"""

NOCA_VERSION = "0.0.2"
NOCA_COMMIT = "0807956d52a0da2664259973ceb5d1e9122dd00f"
RUNNER = "noca-lite"
