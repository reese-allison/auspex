# REQ-1: No lost increments

When every worker has finished, the counter equals the number of workers. Two workers that increment at the same time must not overwrite each other.
