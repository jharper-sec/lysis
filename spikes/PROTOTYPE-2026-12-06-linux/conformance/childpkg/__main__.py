import sys

import childpkg

print(getattr(childpkg, sys.argv[1])(int(sys.argv[2])))
