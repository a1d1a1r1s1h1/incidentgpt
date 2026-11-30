"""`python -m evaluation.campaign` runs the held-out campaign's command line (see `cli`)."""
import sys

from evaluation.campaign.cli import main

sys.exit(main())
