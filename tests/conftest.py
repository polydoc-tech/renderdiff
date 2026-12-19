import pathlib
from collections.abc import Callable
from typing import Any

import pikepdf
import pytest
from helpers import FIXTURES


@pytest.fixture
def edited(tmp_path: pathlib.Path) -> Callable[..., pathlib.Path]:
    """edited(name, fn) saves a copy of a fixture PDF after fn(pdf) changed it."""
    count = 0

    def make(
        name: str, fn: Callable[[pikepdf.Pdf], object] | None = None, **save: Any
    ) -> pathlib.Path:
        nonlocal count
        count += 1
        out = tmp_path / f"{count}-{name}"
        with pikepdf.open(FIXTURES / name) as pdf:
            if fn:
                fn(pdf)
            pdf.save(out, **save)
        return out

    return make
