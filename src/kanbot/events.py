"""Change notifications for browsers, sent as server-sent events from GET /api/events.

After each successful write the server publishes what changed: "tickets", "agents" or
"activity" (the scheduler's jobs).
Pages listening to the stream then refetch at once, rather than waiting for a poll.
"""

import queue
import threading

KINDS = ("tickets", "agents", "activity")


class Changes:
    def __init__(self):
        self.lock = threading.Lock()
        self.subscribers = set()

    def subscribe(self):
        """A queue that receives a set of changed kinds per change, or None when closing."""
        subscriber = queue.SimpleQueue()
        with self.lock:
            self.subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber):
        with self.lock:
            self.subscribers.discard(subscriber)

    def publish(self, kind):
        """Announce a change made through this server."""
        self.deliver(kind)

    def deliver(self, *kinds):
        with self.lock:
            subscribers = list(self.subscribers)
        for subscriber in subscribers:
            subscriber.put(frozenset(kinds))

    def close(self):
        with self.lock:
            subscribers = list(self.subscribers)
        for subscriber in subscribers:
            subscriber.put(None)
