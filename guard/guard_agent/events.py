"""An outbound notification channel wakes the existing serialized policy loop."""
import json
import threading


class PolicyEvents:
    def __init__(self, cloud, wake):
        self.cloud, self.wake = cloud, wake
        self.stopped = threading.Event()
        self.socket = None
        self.thread = threading.Thread(target=self.run, name='guard-policy-events', daemon=True)

    def start(self):
        self.thread.start()

    def run(self):
        import websocket
        url = self.cloud.origin.replace('https://', 'wss://', 1).replace('http://', 'ws://', 1) + '/api/v1/agent/events'
        while not self.stopped.is_set():
            try:
                self.socket = websocket.create_connection(url, timeout=15,
                    header={'Authorization': 'Bearer ' + self.cloud.token}, origin=self.cloud.origin,
                    http_no_proxy=['*'])
                # Reconcile once after connecting, including events missed offline.
                self.wake.set()
                while not self.stopped.is_set():
                    data = json.loads(self.socket.recv())
                    if data.get('type') == 'policy_changed':
                        self.wake.set()
            except Exception:
                pass  # The five-second reconciliation loop remains operational.
            finally:
                connection = self.socket
                self.socket = None
                if connection:
                    connection.close()
            self.stopped.wait(5)

    def stop(self):
        self.stopped.set()
        connection = self.socket
        if connection:
            connection.close()

