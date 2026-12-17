API reference
=============

Client
------

.. autoclass:: pystatcan.StatCan
   :members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url, default_timeout,
      rate_limit, throttle_key, logger, error_class, force_user_agent

Errors
------

.. autoexception:: pystatcan.StatCanError

.. autoexception:: pystatcan.ReleaseWindowError

.. autoexception:: pystatcan.TableUnavailableError

Helpers
-------

.. autofunction:: pystatcan.table_number

Constants
---------

.. data:: pystatcan.BASE_URL

   Root of the WDS, ``https://www150.statcan.gc.ca/t1/wds/rest/``.

.. data:: pystatcan.WDS_LIMIT

   The request limit the client enforces: 25 requests a second per address,
   from the WDS user guide.

.. data:: pystatcan.VECTORS_PER_REQUEST

   Vectors or coordinates sent in one request (100).

Command line
------------

.. autofunction:: pystatcan.cli.cli

``pystatcan.main`` is the same function, under its former name.
