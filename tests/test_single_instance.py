import os
import subprocess
import sys
import unittest

from humantyper.single_instance import ERROR_ACCESS_DENIED, ERROR_ALREADY_EXISTS, MUTEX_NAME, SingleInstance


class Function:
    def __init__(self, result=None, callback=None):
        self.result = result
        self.callback = callback
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        if self.callback:
            return self.callback(*args)
        return self.result


class FakeKernel32:
    def __init__(self, last_error=0, handle=123):
        self.last_error = last_error
        self.created_name = None
        self.closed = []
        self.CreateMutexW = Function(callback=self._create)
        self.GetLastError = Function(result=last_error)
        self.CloseHandle = Function(callback=self._close)
        self.handle = handle

    def _create(self, _attributes, _owner, name):
        self.created_name = name
        return self.handle

    def _close(self, handle):
        self.closed.append(handle)
        return True


class SingleInstanceTests(unittest.TestCase):
    def test_first_process_holds_shared_mutex_until_closed(self):
        kernel32 = FakeKernel32()
        instance = SingleInstance.acquire(kernel32)

        self.assertIsNotNone(instance)
        self.assertEqual(kernel32.created_name, MUTEX_NAME)
        self.assertEqual(kernel32.closed, [])

        instance.close()
        instance.close()
        self.assertEqual(kernel32.closed, [123])

    def test_second_process_closes_its_handle_and_is_rejected(self):
        kernel32 = FakeKernel32(last_error=ERROR_ALREADY_EXISTS)

        self.assertIsNone(SingleInstance.acquire(kernel32))
        self.assertEqual(kernel32.closed, [123])

    def test_inaccessible_global_mutex_is_treated_as_an_existing_instance(self):
        kernel32 = FakeKernel32(last_error=ERROR_ACCESS_DENIED, handle=0)
        self.assertIsNone(SingleInstance.acquire(kernel32))
        self.assertEqual(kernel32.closed, [])

    @unittest.skipUnless(os.name == "nt", "Windows named mutex integration test")
    def test_real_mutex_rejects_a_different_process(self):
        probe = SingleInstance.acquire()
        if probe is None:
            self.skipTest("A Human Typer instance already owns the system mutex")
        probe.close()
        child_code = (
            "import os, sys, time; sys.path.insert(0, os.getcwd()); "
            "from humantyper.single_instance import SingleInstance; guard=SingleInstance.acquire(); "
            "print('acquired' if guard else 'rejected', flush=True); time.sleep(10)"
        )
        child = subprocess.Popen(
            [sys.executable, "-c", child_code],
            cwd=os.path.dirname(os.path.dirname(__file__)),
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(child.stdout.readline().strip(), "acquired")
            self.assertIsNone(SingleInstance.acquire())
        finally:
            child.terminate()
            child.wait(timeout=5)
            child.stdout.close()


if __name__ == "__main__":
    unittest.main()
