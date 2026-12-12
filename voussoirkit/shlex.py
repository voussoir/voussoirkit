'''
This is a single-file amalgamation of mslex and oslex.
'''

'''
MSLEX: https://github.com/smoofra/mslex

Apache Software License 2.0

Copyright (c) 2019, Lawrence D'Anna

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
'''

'''
OSLEX: https://github.com/petamas/oslex

MIT License

Copyright (c) 2023 Tamás PEREGI

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
'''
import itertools
import os
import re
import shlex

class MSLexError(ValueError):
    pass

# MSLEX ############################################################################################

# On windows, before a command line argument becomes a char* in a program's
# argv, it must be parsed by both cmd.exe, and by CommandLineToArgvW.
# For some strings there is no way to quote them so they will parse correctly
# in both situations.

CMD_META = r'([\"\^\&\|\<\>\(\)\%\!])'
CMD_META_OR_SPACE = r'[\s\"\^\&\|\<\>\(\)\%\!]'
CMD_META_INSIDE_QUOTES = r'([\"\%\!])'
SPLIT_PATTERN = r'(\s+)|(\\*)(\"+)|(.[^\s\\\"]*)'

def _iter_arg_msvcrt(peek, i):
    quote_mode = False
    for m in itertools.chain([peek], i):
        (space, slashes, quotes, text) = m.groups()
        if space:
            if quote_mode:
                yield space
            else:
                return
        elif quotes:
            n_slashes = len(slashes)
            n_quotes = len(quotes)
            slashes_odd = bool(n_slashes % 2)
            yield '\\' * (n_slashes // 2)
            magic_sum = n_quotes + quote_mode + 2 * slashes_odd
            yield '"' * (magic_sum // 3)
            quote_mode = (magic_sum % 3) == 1
        else:
            yield text

def split_msvcrt(s):
    '''
    Split a string of command line options like msvcrt.dll does.

    This parses arguments the same way CommandLineToArgvW does, except it does
    not treat argv[0] specially. Specifically, it is the same as
    CommandLineToArgvW("foo.exe " + s)[1:]

    If the first word of s is a valid command name, then it cannot contain any
    quotes, so this is the same as CommandLineToArgvW(s).

    https://learn.microsoft.com/en-us/windows/win32/api/shellapi/nf-shellapi-commandlinetoargvw
    https://devblogs.microsoft.com/oldnewthing/20140411-00/?p=1273
    '''
    i = re.finditer(SPLIT_PATTERN, s.lstrip())
    return [''.join(_iter_arg_msvcrt(m, i)) for m in i]

def _iter_arg_ucrt(peek, i):
    quote_mode = False
    for m in itertools.chain([peek], i):
        (space, slashes, quotes, text) = m.groups()
        if space:
            if quote_mode:
                yield space
            else:
                return
        elif quotes:
            if slashes:
                yield slashes[:len(slashes) // 2]
                if len(slashes) % 2:
                    yield '"'
                    quotes = quotes[1:]
            while quotes:
                if quote_mode and len(quotes) >= 2:
                    yield '"'
                    quotes = quotes[2:]
                else:
                    quote_mode = not quote_mode
                    quotes = quotes[1:]
        else:
            yield text

def split_ucrt(s):
    '''
    Split a string of command line options like UCRT does.

    This should compute the same function that is used by a modern windows C
    runtime library to convert arguments in GetCommandLineW to individual
    arguments found in argv, except it does not treat argv[0] specially.

    https://learn.microsoft.com/en-us/cpp/c-language/parsing-c-command-line-arguments
    '''
    i = re.finditer(SPLIT_PATTERN, s.lstrip())
    return [''.join(_iter_arg_ucrt(m, i)) for m in i]

def strip_carets_like_cmd(s, check=True):
    '''
    Interpret caret escaping like cmd.exe does, returning the string with any
    carets interpreted as an escape character.

    check:
        Raise MSLexError on unquoted metacharacters.
    '''
    def i():
        quote_mode = False
        for m in re.finditer(r'(\^.?)|(\")|([^\^\"]+)', s):
            (escaped, quote, text) = m.groups()
            if escaped:
                if quote_mode:
                    yield escaped
                    if len(escaped) > 1:
                        if escaped[1] == '"':
                            quote_mode = False
                        elif check and escaped[1] in '!%':
                            raise MSLexError(f'Unquoted CMD metacharacters in string: {s!r}')
                else:
                    yield escaped[1:]
            elif quote:
                yield '"'
                quote_mode = not quote_mode
            else:
                yield text
                if check:
                    meta = CMD_META_INSIDE_QUOTES if quote_mode else CMD_META
                    if re.search(meta, text):
                        raise MSLexError(f'Unquoted CMD metacharacters in string: {s!r}')

    return ''.join(i())

def _escape_quotes(s):
    '''
    Escape any quotes found in string by prefixing them with an appropriate
    number of backslashes.
    '''
    def parts():
        for m in re.finditer(r'(\\*)(\"+)|(\\+|[^\\\"]+)', s):
            (slashes, quotes, text) = m.groups()
            if quotes:
                yield slashes
                yield slashes
                yield r'\"' * len(quotes)
            else:
                yield text

    return ''.join(parts())

def _wrap_in_quotes(s):
    '''
    Wrap a string whose internal quotes have been escaped in double quotes.
    This handles adding the correct number of backslashes in front of the
    closing quote.
    '''
    return '"' + re.sub(r'(\\+)$', r'\1\1', s) + '"'

def _quote_for_cmd(s):
    '''
    Quote a string for cmd. Split the string into sections that can be quoted
    (or used verbatim), and runs of % and ! characters which must be escaped
    with carets outside of quotes, and runs of quote characters, which must be
    escaped with a caret for cmd.exe, and a backslash for CommandLineToArgvW.
    '''
    def f(m):
        (quotable, subst) = m.groups()
        if quotable:
            # A trailing backslash could combine a backslash escaping a
            # quote, so it must be quoted
            if re.search(CMD_META_OR_SPACE, quotable) or quotable.endswith('\\'):
                return _wrap_in_quotes(quotable)
            return quotable
        elif subst:
            return '^' + subst
        else:
            return '\\^"'

    return re.sub(r'([^\%\!\"]+)|([\%\!])|"', f, s)

# OSLEX ############################################################################################

def split_ms(
        command,
        *,
        ms_like_cmd=True,
        ms_check=True,
        ms_ucrt=None,
        sh_comments=False,
        sh_posix=True,
    ):
    '''
    Split a string of command line arguments like DOS and Windows do.

    ms_like_cmd:
        If True, emulate both cmd.exe and CommandLineToArgvW. Since cmd.exe is
        a shell, and can run external programs, this function obviously cannot
        emulate everything it does. However if the string passed in would be
        parsed by cmd as a quoted literal, without command invocations like
        &whoami, and without string substitutions like %PATH%, then this
        function will split it accurately.
        If False, split the string like CommandLineToArgvW does.

    ms_check:
        Raise MSLexError if cmd metacharacters occur in the string without
        being quoted.

    ms_ucrt:
        If True, parse like a modern C runtime. If False, parse like
        msvcrt.dll. If None, raise MSLexError if the two methods disagree.

    sh_comments, sh_posix:
        Ignored.

    This does not treat argv[0] specially as described in Microsoft's
    documentation, because this function does not have any way of knowing if
    the first word is meant to be used as the program name. If it is, then it
    should be a valid path name, so it can not contain quotes, so both methods
    of interpretation will give the same answer.
    '''
    if ms_like_cmd and re.search(CMD_META, command):
        command = strip_carets_like_cmd(command, check=ms_check)

    if ms_ucrt is None:
        result = split_ucrt(command)
        if result != split_msvcrt(command):
            raise MSLexError(f'String is ambiguous, legacy and modern runtimes disagree: {command!r}')
        return result
    elif ms_ucrt:
        return split_ucrt(command)
    else:
        return split_msvcrt(command)

def split_sh(
        command,
        *,
        ms_like_cmd=True,
        ms_check=True,
        ms_ucrt=None,
        sh_comments=False,
        sh_posix=True,
    ):
    '''
    Split a string of command line arguments using shlex.split.

    ms_like_cmd, ms_check, ms_ucrt:
        Ignored.
    '''
    return shlex.split(command, comments=sh_comments, posix=sh_posix)

def quote_ms(arg, *, ms_for_cmd=True):
    '''
    Quote a string for use as a command line argument in DOS or Windows.

    ms_for_cmd:
        If True, quote the string so the result will be parsed correctly by
        cmd.exe and then by CommandLineToArgvW. If False, quote the string so
        the result will be parsed correctly when passed directly to
        CommandLineToArgvW.
    '''
    arg = str(arg)
    if not arg:
        return '""'

    if not ms_for_cmd:
        if not re.search(r'\s', arg):
            return _escape_quotes(arg)
        return _wrap_in_quotes(_escape_quotes(arg))

    if not re.search(CMD_META_OR_SPACE, arg):
        return arg

    quoted = _quote_for_cmd(arg)
    if not re.search(r'[\s\"]', arg):
        # For example the string «x\!» can be quoted as «x\^!», but
        # _quote_for_cmd would quote it as «"x\\"^!»
        alt = re.sub(CMD_META, r'^\1', arg)
        if len(alt) < len(quoted):
            return alt
    return quoted

def quote_sh(arg, *, ms_for_cmd=True):
    '''
    Quote a string using shlex.quote.

    ms_for_cmd:
        Ignored.
    '''
    return shlex.quote(str(arg))

def join_ms(command, *, ms_for_cmd=True):
    '''
    Quote and concatenate a list of strings for use as a command line in DOS
    or Windows. See quote_ms for ms_for_cmd.
    '''
    return ' '.join(quote_ms(arg, ms_for_cmd=ms_for_cmd) for arg in command)

def join_sh(command, *, ms_for_cmd=True):
    '''
    Quote and concatenate a list of strings using shlex.join.

    ms_for_cmd:
        Ignored.
    '''
    return shlex.join(str(arg) for arg in command)

####################################################################################################

if os.name == 'nt':
    split = split_ms
    quote = quote_ms
    join = join_ms
else:
    split = split_sh
    quote = quote_sh
    join = join_sh
