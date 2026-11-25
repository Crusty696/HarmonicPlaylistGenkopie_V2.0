"""Report actual provisional playlist changes without changing strategy results."""


class OrderProgress:
    def __init__(self, emit, cancel_check=None):
        self.emit = emit
        self.cancel_check = cancel_check
        self.order = ()

    def update(self, tracks):
        order = tuple(tracks)
        common = 0
        for old, new in zip(self.order, order):
            if old is not new:
                break
            common += 1
        if common < len(self.order):
            self.emit(common, None)
        for index in range(common, len(order)):
            if self.cancel_check and self.cancel_check():
                raise InterruptedError("Playlist generation cancelled")
            self.emit(index + 1, order[index])
        self.order = order
