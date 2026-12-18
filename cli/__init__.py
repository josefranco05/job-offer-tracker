"""Command-line interfaces: one Typer app per component (``finder``, ``tailor``, ...).

The top layer. It parses options, calls into the components and prints results; the work stays
in the components. It may import any component and shared package, and nothing imports it.
"""
