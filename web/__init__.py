"""Reading public web pages, shared by every component (finder, tailor, ...).

``web.fetch`` is the only way out to the network: blocklist, robots.txt, rate limits, retries and
block detection apply to every request, whoever makes it. ``web.page`` is a fetched page and its
derived views, and ``web.extract`` reads job postings out of one.

Nothing in here may import from a component package: the dependency only goes the other way.
"""
