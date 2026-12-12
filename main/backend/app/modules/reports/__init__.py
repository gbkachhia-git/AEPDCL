"""Reports & analytics (M12): 12 downloadable reports (PDF / Excel / CSV) built from live database data.

Layout: ``base`` (registry, request context, calculations) · ``calc`` (shared pandas helpers) · ``builders/*`` (one function per report)
· ``service`` (assemble → render → store → audit) · ``router`` (REST) · ``hooks`` (schedule runner).
"""
