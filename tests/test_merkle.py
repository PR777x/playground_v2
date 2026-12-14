from __future__ import annotations

import hashlib

import pytest

from stamp import merkle


def leaves(n: int) -> list[bytes]:
    return [merkle.leaf_hash(str(i).encode()) for i in range(n)]


@pytest.mark.parametrize("n", range(1, 34))
def test_every_proof_verifies(n: int) -> None:
    ls = leaves(n)
    r = merkle.root(ls)
    for i in range(n):
        proof = merkle.inclusion_proof(i, ls)
        assert merkle.verify_inclusion(i, n, ls[i], proof, r)


@pytest.mark.parametrize("n", [2, 3, 5, 8, 13])
def test_wrong_leaf_index_or_root_fails(n: int) -> None:
    ls = leaves(n)
    r = merkle.root(ls)
    proof = merkle.inclusion_proof(0, ls)
    assert not merkle.verify_inclusion(0, n, merkle.leaf_hash(b"evil"), proof, r)
    assert not merkle.verify_inclusion(1, n, ls[0], proof, r)
    assert not merkle.verify_inclusion(0, n, ls[0], proof, b"\x00" * 32)


def test_out_of_range() -> None:
    with pytest.raises(IndexError):
        merkle.inclusion_proof(3, leaves(3))
    assert not merkle.verify_inclusion(3, 3, b"", [], b"")
    assert not merkle.verify_inclusion(0, 0, b"", [], b"")


def test_rfc6962_shape() -> None:
    # Three leaves split as (0,1) | 2 -- not (0,1) | (2,2).
    a, b, c = leaves(3)
    expected = merkle.node_hash(merkle.node_hash(a, b), c)
    assert merkle.root([a, b, c]) == expected


def test_no_duplicate_last_leaf_collision() -> None:
    # CVE-2012-2459: [a,b,c] must not share a root with [a,b,c,c].
    a, b, c = leaves(3)
    assert merkle.root([a, b, c]) != merkle.root([a, b, c, c])


def test_domain_separation() -> None:
    a, b = leaves(2)
    # An interior node must not be forgeable as a leaf.
    assert merkle.leaf_hash(a + b) != merkle.node_hash(a, b)
    assert merkle.root([]) == hashlib.sha256(b"").digest()


def test_long_proof_extra_elements_fail() -> None:
    ls = leaves(4)
    r = merkle.root(ls)
    proof = merkle.inclusion_proof(2, ls)
    assert not merkle.verify_inclusion(2, 4, ls[2], proof + [b"\x00" * 32], r)
    assert not merkle.verify_inclusion(2, 4, ls[2], proof[:-1], r)
