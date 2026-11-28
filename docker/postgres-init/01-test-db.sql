-- Separate database for the test suite, so tests never touch dev data.
-- Runs only on first initialisation of the named volume.
CREATE DATABASE finder_test OWNER finder;
