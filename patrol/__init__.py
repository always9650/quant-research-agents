"""LLM-free patrol: scripts that keep an agent organisation moving without spending model tokens.

Every script here follows the same shape:

* read state from the work tracker through :mod:`patrol.tracker` (one thin interface, one fake);
* decide with a pure function that takes ``now`` as an argument, so every rule is testable;
* act only with ``--apply`` (``cron_guard`` is the exception: it wraps a cron line, and a wrapper
  that does nothing by default would be no alarm at all).

The point of running these as plain scheduled scripts rather than as an agent is that they keep
working exactly when agents cannot: when the model's usage limit is exhausted, or when a
machine's credentials have expired.
"""
