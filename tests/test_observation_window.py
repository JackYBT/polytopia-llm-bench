"""Presentation preserves public facts/order/types and bounds model memory."""
import copy
import json
import unittest

from bench.compact import wire
from bench.observation_window import ObservationWindow, WindowProfile, blocks_window, decode_window, pack_legal, unpack_legal, window_blocks


def packet(turn=0):
    return {'format':'public-columns-v1','state':{'turn':turn,'viewer':1},
            'players':{'fields':['id'],'rows':[[1]]},'fog':{'explored':False},
            'tiles':{'fields':['index','terrain'],'rows':[[i,2] for i in range(150)]},
            'units':{'fields':['index','id'],'rows':[[7,1]]},'improvements':{'fields':[],'rows':[]},
            'action_types':[['Move',['PlayerId','UnitId','Origin','Target']]],
            'actions':[[0,1,1,{'x':7,'y':0},{'x':i,'y':0}] for i in range(6)]}


class ObservationWindowTests(unittest.TestCase):
    def test_legal_roundtrip_including_interleaving_and_types(self):
        commands = [{'Move':{'PlayerId':1,'UnitId':j,'Origin':{'x':2,'y':3},'Target':{'x':i,'y':3}}}
                    for j in range(3) for i in range(30)]
        commands.insert(7, {'Odd':{'null':None,'bool':False,'int':0,'float':0.0,'object':{},'array':[]}})
        self.assertEqual(wire(unpack_legal(pack_legal(commands))), wire(commands))
        self.assertEqual(unpack_legal(pack_legal([])), [])

    def test_menu_never_larger_than_v1_candidate(self):
        commands=[{'Move':{'PlayerId':1,'UnitId':1,'Origin':{'x':2,'y':3},'Target':{'x':i,'y':4}}}for i in range(100)]
        old={'format':'public-menu-v1','action_types':[['Move',['PlayerId','UnitId','Origin','Target']]],
             'actions':[[0,*x['Move'].values()]for x in commands]}
        self.assertLessEqual(len(wire(pack_legal(commands))),len(wire(old)))

    def test_delta_and_cached_messages_prefix_are_exact(self):
        window=ObservationWindow()
        first=window.begin(packet(),{'notes':''})
        window.finish([{'Move':{'UnitId':1}}])
        latest=packet(1);latest['units']['rows'][0][0]=8
        second=window.begin(latest,{'notes':'x'})
        self.assertEqual(second[:len(first)],first)
        self.assertIn('patch',json.loads(second[-1]['content'])['observation'])
        board,legal=decode_window(second)
        expected=copy.deepcopy(latest);expected.pop('actions');expected.pop('action_types')
        self.assertEqual(board,expected)
        self.assertEqual(len(legal),6)

    def test_window_resets_without_omitting_current_public_data(self):
        window=ObservationWindow()
        for turn in range(7):
            messages=window.begin(packet(turn),{'turn':turn},notebook='same notes')
            self.assertEqual(decode_window(messages)[0]['state']['turn'],turn)
            self.assertLessEqual(sum(m['role']=='user'for m in messages),3)
            if turn%3==0:self.assertIn('full',json.loads(messages[0]['content'])['observation'])
            window.finish([])

    def test_no_cross_game_or_private_feedback(self):
        a,b=ObservationWindow(),ObservationWindow()
        self.assertEqual(a.begin(packet(),{}),b.begin(packet(),{}))
        with self.assertRaises(ValueError):a.finish([],feedback=['enemy secretly has climbing'])
        a.finish([],feedback=['move blocked'])
        self.assertEqual(len(ObservationWindow().begin(packet(1),{})),1)

    def test_notebook_frozen_and_no_reasoning_in_recap(self):
        window=ObservationWindow();window.begin(packet(),{},notebook='learned')
        window.finish([],notes='brief')
        self.assertEqual(set(json.loads(window.messages[-1]['content'])),{'accepted_actions','notes','feedback'})
        with self.assertRaises(ValueError):window.begin(packet(1),{},notebook='different')

    def test_history_byte_limit_uses_a_fresh_full_checkpoint(self):
        window=ObservationWindow(WindowProfile(history_bytes=1))
        window.begin(packet(),{});window.finish([])
        value=window.begin(packet(1),{})
        self.assertEqual(len(value),1)
        self.assertEqual(window.last_reset_reason,'history_bytes')

    def test_text_blocks_keep_previous_cache_boundaries(self):
        window=ObservationWindow()
        first=window_blocks(window.begin(packet(),{}))
        window.finish([])
        messages=window.begin(packet(1),{})
        second=window_blocks(messages)
        self.assertEqual(second[:len(first)],first)
        self.assertEqual(blocks_window(second),messages)
        self.assertEqual(decode_window(blocks_window(second))[0]['state']['turn'],1)
        # Cache markers are transport metadata, not part of any text content.
        marked=copy.deepcopy(second);marked[-1]['cache_control']={'type':'ephemeral'}
        self.assertEqual(blocks_window(marked),messages)
        with self.assertRaises(ValueError):window_blocks([{'role':'system','content':'{}'}])


if __name__=='__main__':unittest.main()
