"""Block contract: each block declares the schema it consumes and produces.

A pipeline is valid only if every block consumes what the previous block
produced. Realism blocks consume and produce the same schema, so they can be
inserted or removed without touching their neighbours. v1 runs with an empty
realism chain (ideal data) and records that fact in every manifest.
"""


class Block:
    name = 'block'
    version = '0'
    consumes = None
    produces = None

    def run(self, data, ctx):
        raise NotImplementedError

    def describe(self):
        return dict(name=self.name, version=self.version, consumes=self.consumes, produces=self.produces)


class Pipeline:
    def __init__(self, blocks):
        self.blocks = list(blocks)
        for a, b in zip(self.blocks, self.blocks[1:]):
            if a.produces != b.consumes:
                raise ValueError(f'Block {b.name} consumes {b.consumes!r} but {a.name} produces {a.produces!r}')

    def run(self, data, ctx):
        for block in self.blocks:
            data = block.run(data, ctx)
        return data

    def describe(self):
        return [b.describe() for b in self.blocks]


L1_SCHEMA = 'bastion.l1.angles/1'


class RealismBlock(Block):
    """Base for realism steps on L1 measurements (noise, misses, false alarms...).

    Contract: consume and produce L1_SCHEMA; never read truth columns into the
    observable columns; draw randomness only from ctx['rng'].
    """
    consumes = L1_SCHEMA
    produces = L1_SCHEMA


def realism_chain(names):
    """v1 registry is empty on purpose; deferred items are listed in 01."""
    registry = {}
    unknown = [n for n in names if n not in registry]
    if unknown:
        raise ValueError(f'Unknown realism blocks {unknown}; v1 has none implemented')
    return [registry[n]() for n in names]
