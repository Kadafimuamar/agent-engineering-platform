from helper import normalize as clean


class Service:
    def handle(self, value):
        return clean(value)
