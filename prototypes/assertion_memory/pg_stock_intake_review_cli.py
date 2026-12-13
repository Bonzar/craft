"""Disconnected CLI, keeping the policy-reviewed worker type's canonical import identity."""
import asyncio
from .pg_stock_intake_review import exact_transport_proof

if __name__=='__main__':
    asyncio.run(exact_transport_proof())
