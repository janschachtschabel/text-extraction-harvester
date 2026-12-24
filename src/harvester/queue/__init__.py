"""The queue: runs, their pages, and how these get to the workers and back.

- ``store``: what users see and steer; ``models``: the tables.
- ``planner``: decides which page goes to which worker; pure. ``limits``: the rates.
- ``scheduler``: one round of planning on the database. ``ledger``: what happens to pages that
  are at a worker.
- ``worker_loop``: talks to one worker. ``dispatcher``: runs all of it beside the web server.
"""
