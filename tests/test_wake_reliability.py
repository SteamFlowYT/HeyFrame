"""False-wake regression tests: grammar hallucinations are not enough."""
from __future__ import annotations
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from listener import Recognizer

class HallucinatingASR:
    """Constrained Vosk returns hey frame even when ambient speech disagrees."""
    def __init__(self, model, rate, grammar=None):
        self.grammar=grammar
        self.last=b''
    def AcceptWaveform(self, chunk):
        if chunk:
            self.last=chunk
        return chunk.endswith(b'|end')
    def _value(self):
        actual=self.last.decode('ascii','ignore').replace('|end','').strip()
        if self.grammar and 'sarcastic mode' not in self.grammar:
            return 'hey frame' # constrained grammar always guesses a wake word
        return actual
    def Result(self):
        return json.dumps({'text':self._value()})
    def PartialResult(self):
        return json.dumps({'partial':self._value()})
    def FinalResult(self):
        return json.dumps({'text':self._value()})


def utterance(rec, phrase):
    for _ in range(5):
        rec.feed(phrase.encode('ascii'))
    rec.feed((phrase+'|end').encode('ascii'))


class ReliableWakeTests(unittest.TestCase):
    def test_speakers_and_unrelated_conversation_do_not_activate(self):
        for phrase in ('how is your game going', 'frame rate is awesome',
                       'the cake is a lie', 'computer start recording'):
            with self.subTest(phrase=phrase):
                called=[]
                r=Recognizer(object(),HallucinatingASR,called.append)
                utterance(r,phrase)
                self.assertEqual(r.state,'wake')
                self.assertEqual(called,[])

    def test_actual_wake_still_opens_short_command(self):
        received=[]
        r=Recognizer(object(),HallucinatingASR,received.append)
        utterance(r,'hey frame portal quote')
        self.assertEqual(received,['portal quote'])
        self.assertEqual(r.state,'wake')

    def test_only_completed_wake_can_enter_command_state(self):
        r=Recognizer(object(),HallucinatingASR,lambda _:None)
        for _ in range(12):
            r.feed(b'hey frame')
        self.assertEqual(r.state,'wake')
        r.feed(b'hey frame|end')
        self.assertEqual(r.state,'command')

    def test_cooldown_blocks_repeat_trigger(self):
        now=[10.]
        received=[]
        r=Recognizer(object(),HallucinatingASR,received.append,clock=lambda:now[0])
        utterance(r,'hey frame portal quote')
        self.assertEqual(len(received),1)
        now[0]=11.0
        utterance(r,'hey frame portal quote')
        self.assertEqual(len(received),1)
        now[0]=15.0
        utterance(r,'hey frame portal quote')
        self.assertEqual(len(received),2)

    def test_failed_unrestricted_verifier_rejects_candidate(self):
        received=[]
        r=Recognizer(object(),HallucinatingASR,received.append)
        utterance(r,'video games are fun')
        self.assertEqual(received,[])
        self.assertEqual(r.state,'wake')

if __name__ == '__main__':
    unittest.main()
