"""Run one scheduled model-assisted data pass independently of exam recovery."""
import asyncio

from app.services.model_assisted_collection import run_once


if __name__ == '__main__':
    print(asyncio.run(run_once()))
