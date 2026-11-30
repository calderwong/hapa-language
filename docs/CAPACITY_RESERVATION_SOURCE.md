# Capacity reservation source

This source branch carries the capacity reservation coordinator and exclusive
publication primitives from the retained Language restore-safety checkout at
`5c3c86c4db9ceebfc7fd178e91ffa2f830313d4c`. Its base is the canonical public
Language source at `c3d6e9b`. The coordinator remains a library on this branch.

The tests use temporary directories and injected capacity probes. Run them
with `python3 -B -m unittest discover -s tests -p test_capacity_reservations.py`.
The retained integration also contains backup, service, and corpus call sites.
Those remain in their owning checkout and need separate integration review.
