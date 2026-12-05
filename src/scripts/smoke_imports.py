import sys

sys.path.insert(0, "src")

import core.config
import core.exceptions
import core.logging
import core.metrics
import core.security
import core.tokens

print("imports OK")
print("metrics sample:\n" + core.metrics.registry.render()[:200])
