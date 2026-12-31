#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Read the private capture once before opening a release index."""

from .nested_tar import Stop
from .release import _open
from .release_records import qualified_element, relative, sha
from .release_review import search_limits
from .release_variant import CachedVariant


def bind_variant(args, timeout):
    if args is None:
        return None
    from bst_tools.cas.observation import variant_roots

    if not isinstance(args, (list, tuple)) or len(args) != 5:
        raise ValueError("Expected capture, package, strong key, repository and qualified element")
    path, package, key, repository, element = args
    sha(key)
    relative(repository, "repository")
    qualified_element(element)
    limits = search_limits(timeout=timeout)
    try:
        with _open(path) as stream:
            roots, identity = variant_roots(stream, package, key, limits.check)
    except Stop as exc:
        raise ValueError("CAS capture time limit exceeded") from exc
    return CachedVariant(repository, element, key, roots, identity)
