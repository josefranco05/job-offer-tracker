"""LLM provider layer shared by every component (finder, tailor, scorer, ...).

Nothing in here may import from a component package: the dependency only goes the other way.
"""
