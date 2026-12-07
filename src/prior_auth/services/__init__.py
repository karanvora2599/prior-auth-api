"""Use cases. Each public function is one unit of work and commits exactly once (or not at
all, if it raises). Routers translate HTTP to these calls; rules live in ``prior_auth.rules``.
"""
