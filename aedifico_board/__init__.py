"""Aedifico board live server package.

Top-level dir was renamed from 'aedifico' to 'aedifico_board' because a
package named 'aedifico' shadowed the flat aedifico.py CLI module, breaking
`from aedifico import main` (CI). See specs/board-live-server.md.
"""

__version__ = "0.1.0"
