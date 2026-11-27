"""One consistent V6 system prompt (TRACK2 S2/S3, infra 08:5x 2026-11-12).

The legacy prompt stacked POLICY, a profile JSON line, the whole rulebook (whose protocol prose describes an older
benchmark), a mandatory-choice amendment, A1, A3, an A05 override, the V6 memory contract ("supersedes ...") and a
V6 match contract ("overrides historical ... descriptions"). This module builds instead:

  1. ONE protocol head generated from the job's frozen settings (match, turn, replies, memory, Python, encodings);
  2. the game mechanics of the rulebook, byte-exact: the Geography/Economy/Units prose, the first Diplomacy paragraph,
     the static tables, the mechanical reference and the enum mappings. Only the book's own protocol section, its
     LocalGame/practice paragraph and the appended A05 guidance (now stated once in the head) are left out.

The head contains no model-, provider- or memory-condition-specific text: it is identical for every model and for
conditions A and B (the condition sentence stays in context.memory_condition, as before). Every number in it comes
from the frozen profile objects, so a later amendment changes one value, not a stack of overlays.

S3: the public board gets name columns next to the integer ids (unit_name, improvement_name, tech_names). The names
come from the same rulebook enum mappings the model reads, decoded with their value_at rules.
"""
from __future__ import annotations
import copy
import json
from pathlib import Path

PROTOCOL_HEADING='## Protocol and victory\n'
MECHANICS_HEADING='## Geography and observations\n'
TABLES_HEADING='## Complete static tables (lossless columnar JSON)\n'
ENUM_HEADING='## Complete enum mappings (lossless)\n'
GUIDANCE_HEADING='\n## Neutral Python tool guidance'
PRACTICE_PARAGRAPH_START='The compiled local engine creates practice games through `LocalGame(config_json)`'

FRAMES_SENTENCE=('A sequence frames starts with a full packet; subsequent path/value patches replace dictionary keys or array '
                 'indices. It reconstructs the exact current public packet, never hidden state.')   # window-only wording

# Single place for the submission semantics. BENCH's S1 (per-action refusal) changes this sentence with its code.
SUBMIT_RULE=('submit_turn checks every command in order, skips refused commands and still runs later commands. '
             'Each command has a zero-based index and status: accepted, publicly_unavailable (not in the current '
             'public menu), blocked (generic true-state refusal), or not_executed (the game or turn already ended). '
             'A refusal leaves the turn open for your remaining requests unless you explicitly EndTurn; a fully '
             'successful list ends it automatically when no mandatory choice is pending. A public pending choice '
             'returns "resolve pending choice"; other feedback is "move blocked" or "action unavailable". '
             'A blocked action reveals no hidden reason.')

def mechanics_of(book:str)->str:
    """The byte-exact game-mechanics part of the rulebook (see module docstring). Raises if the book layout changed."""
    for heading in (PROTOCOL_HEADING,MECHANICS_HEADING,TABLES_HEADING,ENUM_HEADING):
        if book.count(heading)!=1:raise ValueError('rulebook layout changed: '+heading.strip())
    start=book.index(MECHANICS_HEADING);tables=book.index(TABLES_HEADING)
    end=book.find(GUIDANCE_HEADING,tables)
    end=len(book) if end<0 else end
    prose=book[start:tables]
    if prose.count(PRACTICE_PARAGRAPH_START)!=1:raise ValueError('rulebook layout changed: practice paragraph')
    cut=prose.index(PRACTICE_PARAGRAPH_START)
    after=prose.index('\n\n',cut)   # the practice paragraph is the last paragraph before the tables heading
    if prose[after:].strip():raise ValueError('rulebook layout changed: text after the practice paragraph')
    return prose[:cut].rstrip('\n')+'\n\n'+book[tables:end].rstrip('\n')+'\n'

def enum_maps(book:str)->dict[str,dict[int,str]]:
    """Every enum of the rulebook as {value: first display name}, honouring value_at (see the enum section text)."""
    out={}
    for line in book[book.index(ENUM_HEADING):].splitlines():
        if not line.startswith('{"'):continue
        (name,spec),=json.loads(line).items()
        value=0;values={}
        for i,label in enumerate(spec['names']):
            if str(i) in spec.get('value_at',{}):value=spec['value_at'][str(i)]
            values.setdefault(value,label);value+=1
        out[name]=values
    return out

def _add_column(table:dict,after:str,field:str,mapping:dict[int,str])->dict:
    if not isinstance(table,dict) or after not in table.get('fields',[]):return table
    position=table['fields'].index(after)+1
    return {**table,'fields':[*table['fields'][:position],field,*table['fields'][position:]],
            'rows':[[*row[:position],mapping.get(row[position-1]),*row[position:]] for row in table['rows']]}

def name_board(board:dict,enums:dict[str,dict[int,str]])->dict:
    """S3: public names beside public integer ids. Adds no fact that the ids did not already state."""
    named=copy.deepcopy(board)
    named['units']=_add_column(named.get('units'),'unit_type','unit_name',enums['unit_data_type'])
    named['improvements']=_add_column(named.get('improvements'),'improvement_type','improvement_name',enums['improvement_data_type'])
    me=(named.get('state') or {}).get('me')
    if isinstance(me,dict) and isinstance(me.get('techs'),list):
        items=list(me.items());position=[k for k,_ in items].index('techs')+1
        items.insert(position,('tech_names',[enums['tech_data_type'].get(t) for t in me['techs']]))
        named['state']={**named['state'],'me':dict(items)}
    return named

def strip_names(board:dict)->dict:
    """Inverse of name_board, for consumers of the raw public columns."""
    plain=copy.deepcopy(board)
    for kind,field in (('units','unit_name'),('improvements','improvement_name')):
        table=plain.get(kind)
        if isinstance(table,dict) and field in table.get('fields',[]):
            i=table['fields'].index(field)
            plain[kind]={**table,'fields':table['fields'][:i]+table['fields'][i+1:],'rows':[r[:i]+r[i+1:] for r in table['rows']]}
    me=(plain.get('state') or {}).get('me')
    if isinstance(me,dict):me.pop('tech_names',None)
    return plain

def protocol_head(*,game:dict,profile,v6profile,tools:list[str],handicaps:tuple[int,int],codec:str,memory:str)->str:
    """The generated head. game: own player id/seat, own tribe name, size, preset/mode names, win flags, opponent label."""
    p=profile;v=v6profile;opponent_handicap,own_handicap=handicaps
    # Clarify only the current consistent head; historical legacy prompts retain their original bytes.
    codec=codec.replace('Call submit_turn with {"actions":[that command object]};',
                        'Pass that decoded object as an element of the actions JSON array, without quoting or serializing '
                        'the array. Use the exact advertised tool name;')
    win=('You WIN only by capturing the opponent\'s original capital. You LOSE if your own capital is captured, if you are '
         f'eliminated, if the engine ends the game otherwise, or if no capital has fallen after {p.round_cap} rounds. '
         'Scores never decide the game.')
    if not game['win_by_capital'] or game['win_by_extermination']:raise ValueError('head describes capital-only games')
    lines=[
        '# Polytopia benchmark: match and protocol',
        '',
        f'MATCH. Two players on a {game["size"]}x{game["size"]} {game["preset"]} map; game mode {game["mode"]}, capital capture only. '
        f'You are player id {game["player_id"]} (seat {game["seat"]}), tribe {game["tribe"]}. The opponent is the engine\'s built-in AI '
        f'at difficulty {game["difficulty"]}; its identity, tribe and public numbers appear once you meet it. {win} Capital income handicap: '
        f'you {own_handicap}, the opponent {opponent_handicap}. Diplomacy is on under normal engine rules. No external data or training.',
        '',
        f'TURN. Each own turn allows at most {p.calls} ordinary model requests, {p.tool_executions} tool executions and {p.auxiliary_tools} '
        f'auxiliary (non-submit) tool calls, from a game bank of {p.requests_per_game} requests; one request is reserved for every remaining '
        f'own turn, and only the rest can pay for auxiliary or repeated requests. A pending mandatory choice (state.me.pending_trigger, e.g. a city reward) gets '
        'one extra protected request outside the bank: use it only for submit_turn with exactly one legal command resolving that choice. '
        'An unanswered choice lapses without reward and your turn ends normally. '
        'current.context.turn_budget reports exact remaining ordinary requests (including this reply), auxiliary calls and tool executions. '
        'requests_this_turn is the remaining ordinary count, not the original limit. A final-slot notice requires submit_turn in that reply; '
        'no extra ordinary final-answer request is added. An auxiliary may accompany submit_turn if both fit, but its result gets no follow-up after the final slot. '
        f'Tools: {", ".join(tools)}. At most one submit_turn per reply. {SUBMIT_RULE} '
        'Public legal and planning tools can disagree with the true state; a blocked action does not reveal why. '
        'Own unit ids are stable public aliases; enemy ids are not shown.',
        '',
        f'REPLIES. Each reply has a ceiling of {p.completion_tokens} tokens including reasoning; {p.effort} effort with a requested '
        f'{p.reasoning_tokens}-token reasoning budget. Reply only with tool calls, no prose or repeated board. '
        'Call the exact name advertised in the exposed tool schema, including any namespace or prefix. Short tool names in this '
        'document identify their purpose; they are not alternative callable names. Pass arguments as a JSON object. For submit_turn, '
        'actions must be a JSON array of command objects, never a quoted string containing JSON. Argument shape only: '
        '`{"actions":[{"CommandName":{"field":"value"}}],"notes":"optional"}`. CommandName, field and value are placeholders; '
        'replace them with actual commands and values from your public legal menu. Python methods may return JSON strings, but tool '
        'arguments are structured JSON: do not serialize the actions array again. A reply without a tool call, a reply cut off at the '
        'length limit, a malformed submit_turn, or a turn whose requests run out without a submit_turn forfeits that turn: no retry, no '
        'repair; actions already committed stay. A settled model reply with invalid JSON tool arguments also forfeits only that '
        'turn; the game continues and is scored. A malformed post-game workspace update is skipped without changing the result or workspace. '
        'Replies over the ceiling and provider, money or time failures remain unrated infrastructure failures. '
        f'Each own turn has {p.seconds:g} seconds.',
        '',
        'NOTES. notes (at most 50 UTF-8 bytes; longer notes are cut) are shown back to you as current.context.notes. The notes of your '
        'latest parsed submit_turn are kept even when some of its commands were refused or the turn ended without a full submission.',
        '',
        memory,
        '',
        'PYTHON GUIDANCE. Use the supplied observation and game objects in the Python tool; do not paste board data or legal-move lists '
        'already supplied by the harness into your code. Keep code executable, without explanatory prose or repeated board data. '
        'game.legal_moves() and game.player_view() return JSON strings; decode them with json.loads. No other engine object exists.',
        '',
        'NAMES. In the current board, units carry unit_name next to unit_type, improvements carry improvement_name next to '
        'improvement_type, and state.me.tech_names lists the names of state.me.techs. They are the enum names in the rulebook\'s enum '
        'mappings; history patches and the Python observation keep the integer ids only.',
        '',
        codec.replace(FRAMES_SENTENCE,'It is the exact current public packet, never hidden state.').rstrip('\n'),
        '',
        '# Game mechanics (complete rulebook reference)',
        '',
    ]
    return '\n'.join(lines)+'\n'

def game_facts(view:dict,*,seat:int,difficulty:str,enums:dict[str,dict[int,str]])->dict:
    """Facts for the head from the model's own public view at game start (all public)."""
    state=view['global'] if 'global' in view else view['state']['global']
    players=view.get('players') or []
    me=next(p for p in players if p.get('is_self'))
    return {'size':state['width'],'preset':enums['map_preset'].get(state['preset']),'mode':enums['game_mode'].get(state['mode']),
            'win_by_capital':state['win_by_capital'],'win_by_extermination':state['win_by_extermination'],
            'player_id':me['id'],'seat':seat,'tribe':enums['tribe_type'].get(me['tribe']),'difficulty':difficulty.capitalize()}

def load_book(path:Path)->str:return Path(path).read_text()


SHARED_RULEBOOK_BOUNDARY='\n# Current match and tools\n'
MECHANICS_INTRO='# Game mechanics (complete rulebook reference)\n\n'

def shared_rulebook_prompt(head:str,mechanics:str)->str:
    """Lossless layout: fixed mechanics first, variable match contract last.

    Every statement remains byte-exact. The explicit cache breakpoint is before
    the changing contract; this does not assume a provider actually hits cache.
    """
    ending=MECHANICS_INTRO
    if not head.endswith(ending):raise ValueError('generated mechanics heading changed')
    contract=head[:-len(ending)]
    if SHARED_RULEBOOK_BOUNDARY in mechanics or SHARED_RULEBOOK_BOUNDARY in contract:
        raise ValueError('cache boundary collision')
    return MECHANICS_INTRO+mechanics+SHARED_RULEBOOK_BOUNDARY+contract


# ---------------------------------------------------------------- B'/A' (the operator 2026-11-17 02:54 PT)
# protocol_head is unchanged (gate-fingerprinted); the rich-channel session replaces NOTES_50 in its output.
NOTES_50=('NOTES. notes (at most 50 UTF-8 bytes; longer notes are cut) are shown back to you as current.context.notes. The notes of your '
          'latest parsed submit_turn are kept even when some of its commands were refused or the turn ended without a full submission.')

def notes_text(v)->str:
    """A'/B': the NOTES paragraph for the larger note and the auto-shown notes file."""
    limit=v.note_max_bytes;name=v.autoshow_file
    text=(f'NOTES. Every submit_turn may carry notes: free text of at most {limit} UTF-8 bytes. They are shown back to you as '
          'current.context.notes in every later request of this game. Writing notes costs nothing extra: they travel inside your '
          'submit_turn call, so they use no additional request and no tool execution. A longer note is cut at a character boundary '
          'and current.context.notes_truncated then says so. The notes of your latest parsed submit_turn are kept even when some of '
          'its commands were refused or the turn ended without a full submission. Notes last only for the current game: the next '
          'game starts with empty notes.')
    if name is not None:
        persist=('Your workspace persists across this series, so the notes file is still there, and shown, in the next game.'
                 if v.condition=='B' else
                 'Your workspace is erased after this game, so the notes file does not carry into the next game.')
        text+=(f'\n\nNOTES FILE. If your workspace contains the file {name}, its first {v.autoshow_max_bytes} UTF-8 bytes are shown '
               'automatically in every request, including the post-game request, as the block kind=autoshow right after '
               'history_refs. Reading it there costs nothing: no request and no tool execution. Writing or changing it needs a python '
               'call (one of your tool executions; the post-game python call can update it too). The block gives file_bytes and '
               'shown_bytes; a longer file is cut at a character boundary and marked TRUNCATED (quotes, backslashes, newlines and '
               f'control characters take extra encoded space, so slightly fewer bytes may be shown). {persist}')
    return text
