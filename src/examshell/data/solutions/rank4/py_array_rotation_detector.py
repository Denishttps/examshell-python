def array_rotation_detector(arr1: list, arr2: list) -> bool:
    if len(arr1) != len(arr2):
        return False
    if not arr1:
        return True

    size = len(arr1)
    for shift in range(size):
        if all(arr1[(shift + i) % size] == arr2[i] for i in range(size)):
            return True
    return False
