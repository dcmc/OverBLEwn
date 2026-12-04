#!/usr/bin/env python3
"""Model the reference allocator's first two BLE receive allocations.

This uses the selection and split rules at 0xB4222-0xB4294 in the public
1.5.21 application. The input free lists are illustrative, not measurements
of the selected light. No Bluetooth traffic or firmware writes are performed.
"""

from dataclasses import dataclass


@dataclass
class FreeBlock:
    address: int
    size: int


def required_size(requested: int) -> int:
    # 0xB420C-0xB4212: four-byte alignment, header, and guard allowance.
    return ((max(requested, 4) + 7) & ~3) + 4


def allocate(free: list[FreeBlock], requested: int) -> tuple[int, int]:
    needed = required_size(requested)
    candidate = next((i for i, block in enumerate(free)
                      if block.size >= needed), None)
    if candidate is None:
        raise MemoryError(f"no block fits {requested} bytes")

    # The reference walks successors, adopting a fitting block no larger
    # than the current choice. It exits after the third improvement.
    improvements = 0
    for i in range(candidate + 1, len(free)):
        if needed <= free[i].size <= free[candidate].size:
            candidate = i
            improvements += 1
            if improvements > 2:
                break

    block = free[candidate]
    remainder = block.size - needed
    if remainder > 27:  # 0xB4264-0xB4266: split from the high end.
        block.size = remainder
        allocated_address = block.address + remainder
        allocated_size = needed
    else:  # Consume the whole block, including any unusable remainder.
        allocated_address = block.address
        allocated_size = block.size
        free.pop(candidate)
    return allocated_address + 4, allocated_size


def run_case(name: str, sizes: list[int], expected_adjacent: bool) -> None:
    # Gaps keep input free blocks distinct; list order is allocator order.
    free = [FreeBlock(0x410000 + i * 0x10000, size)
            for i, size in enumerate(sizes)]
    state, state_block_size = allocate(free, 24)
    fragment, fragment_block_size = allocate(free, 20)
    adjacent = state - fragment == required_size(20)
    assert adjacent == expected_adjacent, name
    print(f"{name}: free={sizes}, state_block={state_block_size}, "
          f"fragment_block={fragment_block_size}, "
          f"state_minus_fragment={state - fragment}, adjacent={adjacent}")


def main() -> None:
    assert required_size(24) == 32
    assert required_size(20) == 28
    run_case("one_large_free_block", [4096], True)
    run_case("just_large_enough_to_split", [60], True)
    run_case("small_state_block_consumed", [56, 4096], False)
    run_case("smaller_state_block_preferred", [4096, 36], False)
    run_case("fragment_selects_other_block", [80, 28], False)
    print("All illustrative placement checks passed; live placement remains unknown.")


if __name__ == "__main__":
    main()
