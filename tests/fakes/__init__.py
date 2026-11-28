"""The shared fakes of the unit tests, one module per thing they stand in for:

- ``hosts``: the hosts the server's components read (the pool, the gateway's life, the memory
  monitor, the LSP pool), each implementing its Protocols in full;
- ``prover``: a fake session's prover memory (``ProverMemory`` over the fake);
- ``prover_world``: the fake JVM a prover's death is told from (its records, its ends);
- ``header``: the gateway's header read for the simple headers tests write;
- ``processes``: psutil's process table as data, for the process trees.

``tests/repo/test_host_protocols.py`` checks the host fakes against their Protocols."""
