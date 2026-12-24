"""Future Model Context Protocol (MCP) integration.

The HTTP API exposes the same operations the MCP server will expose.  The
planned tools are:

* ``list_models`` / ``search_models`` - query the cached open-model catalog
* ``list_mirrored_models`` / ``mirror_stats`` - inspect the local mirror
* ``mirror_models`` - download models into the mirror
* ``import_models`` - restore mirrored models into the Ollama daemon
* ``verify_mirror`` - verify mirrored content
* ``list_jobs`` / ``get_job`` - track long-running operations

Implement the server with the official ``mcp`` Python SDK (see the ``mcp``
optional dependency in ``pyproject.toml``) and call
:class:`ollama_mirror.service.MirrorService` directly, or wrap the HTTP API
when the service runs as a separate process.
"""
