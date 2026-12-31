"""Exemplar library + few-shot dispatch injection (Aedifico).

Two layers, one mechanism (no parallel store):

- Static curated layer:  exemplars/seeds/*.json — exemplars promoted from
  existing skill lessons/mistakes and from taste-gated human feedback.
- Dynamic layer:         exemplars/pointers.json — pointer registry that the
  correction-curation pipeline ([B]) writes to when it files an exemplar into
  the MemChorus palace; inject.py retrieves each pointer live via
  `memchorus-recall retrieve` and validates the body before injection.

Runtime contract (BC-250-class fleet, qwen3.5:9B): stdlib only, no network
required in static mode, dynamic retrieval is failure-visible (never silent).
"""

__version__ = "0.1.0"
