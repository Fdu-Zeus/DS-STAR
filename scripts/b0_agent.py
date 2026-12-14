"""Run the unmodified official CodeAgent inside the task's low-UID chroot."""

import dataclasses
import json
import os
from pathlib import Path
import signal
import sys
import time
import traceback


bootstrap = json.loads(sys.stdin.readline())
os.environ.clear()
os.environ.update(bootstrap['environment'])
os.umask(0o002)
os.chdir(bootstrap['workspace'])
sys.path[:0] = ['/opt/b0-site-packages', '/opt/b0-baseline']

from smolagents.models import Model, ChatMessage, get_clean_message_list, tool_role_conversions
import utils as official
from prompts import chat_llm_task_prompt
import litellm

litellm.telemetry = False


prefix = bootstrap['protocol_prefix']


def emit(value):
    sys.__stdout__.write('\n' + prefix + json.dumps(value, ensure_ascii=False) + '\n')
    sys.__stdout__.flush()


class TransportFailure(BaseException):
    def __init__(self, status, message):
        self.status = status
        self.message = message


class ProviderModelProxy(Model):
    def __init__(self, model_id, api_base=None, api_key=None, max_tokens=1500, **keywords):
        super().__init__()
        self.model_id = model_id
        self.max_tokens = max_tokens
        self.keywords = keywords

    def __call__(self, messages, stop_sequences=None, grammar=None, max_tokens=1500, tools_to_call_from=None):
        assert not tools_to_call_from
        request = {**self.keywords, 'model': bootstrap['model'],
                   'messages': get_clean_message_list(messages, role_conversions=tool_role_conversions),
                   'max_tokens': self.max_tokens}
        if stop_sequences is not None:
            request['stop'] = stop_sequences
        emit({'type': 'completion', 'request': request})
        line = sys.stdin.readline()
        if not line:
            raise TransportFailure('infrastructure_failed', 'The API bridge closed.')
        reply = json.loads(line)
        if reply.get('error'):
            raise TransportFailure(reply['status'], reply['error'])
        response = reply['response']
        usage = response.get('usage') or {}
        self.last_input_token_count = usage.get('prompt_tokens', 0)
        self.last_output_token_count = usage.get('completion_tokens', 0)
        message = response['choices'][0]['message']
        return ChatMessage(role=message['role'], content=message.get('content') or '')


class RecordingExecutor:
    def __init__(self, executor):
        self.executor = executor
        self.count = 0

    def __getattr__(self, name):
        return getattr(self.executor, name)

    def __call__(self, code, additional_variables):
        self.count += 1
        path = Path('executions') / f'{self.count:05d}'
        path.with_suffix('.py').write_text(code)
        started = time.time()
        metadata = {'started_at': started, 'timeout_seconds': bootstrap['code_timeout_seconds'], 'uid': os.geteuid()}
        signal.setitimer(signal.ITIMER_REAL, bootstrap['code_timeout_seconds'])
        try:
            result = self.executor(code, additional_variables)
            output, logs, final = result
            path.with_suffix('.stdout.txt').write_text(logs)
            path.with_suffix('.output.txt').write_text(str(output))
            path.with_suffix('.stderr.txt').write_text('')
            metadata.update({'status': 'completed', 'is_final_answer': final})
            return result
        except Exception:
            path.with_suffix('.stdout.txt').write_text(self.executor.state.get('print_outputs', ''))
            path.with_suffix('.stderr.txt').write_text(traceback.format_exc())
            metadata['status'] = 'execution_failed'
            raise
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            metadata['elapsed_seconds'] = time.time() - started
            path.with_suffix('.json').write_text(json.dumps(metadata, indent=2))


def execution_timeout(signum, frame):
    raise TimeoutError('The generated code reached its 600-second operational execution timeout.')


def encode_log(value):
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    return str(value)


signal.signal(signal.SIGALRM, execution_timeout)
official.LiteLLMModelWithBackOff = ProviderModelProxy
agent = None
result = {'type': 'final', 'status': 'infrastructure_failed', 'agent_answer': None,
          'execution_uid': os.geteuid(),
          'credential_environment_present': any(name in os.environ for name in ('B0_API_KEY', 'DEEPSEEK_API_KEY'))}
try:
    agent = official.create_code_agent_with_chat_llm(
        model_id='openai/' + bootstrap['model'], api_base=None,
        api_key=None, max_steps=bootstrap['max_steps'])
    agent.python_executor = RecordingExecutor(agent.python_executor)
    prompt = chat_llm_task_prompt.format(ctx_path='data/context', question=bootstrap['task']['question'],
                                         guidelines=bootstrap['task']['guidelines'])
    answer = agent.run(prompt)
    result.update({'status': 'completed', 'agent_answer': str(answer)})
except TransportFailure as error:
    result.update({'status': error.status, 'error_type': 'TransportFailure', 'error_message': error.message})
except Exception as error:
    result.update({'error_type': type(error).__name__, 'error_message': str(error)})
    Path('error.txt').write_text(traceback.format_exc())
finally:
    try:
        if agent is not None:
            Path('agent_logs.json').write_text(json.dumps(agent.logs, default=encode_log, ensure_ascii=False, indent=2))
    except Exception:
        Path('log_serialization_error.txt').write_text(traceback.format_exc())
    finally:
        emit(result)
