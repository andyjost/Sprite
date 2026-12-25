'''The installed stub is the public surface, on either backend.'''
import cytest # from ./lib; must be first
import ast
import builtins
from collections import abc
import inspect
from pathlib import Path
import types
import unittest
import curry


def parameters(args):
  result = [(arg.arg, inspect.Parameter.POSITIONAL_ONLY) for arg in args.posonlyargs]
  result += [(arg.arg, inspect.Parameter.POSITIONAL_OR_KEYWORD) for arg in args.args]
  if args.vararg:
    result.append((args.vararg.arg, inspect.Parameter.VAR_POSITIONAL))
  result += [(arg.arg, inspect.Parameter.KEYWORD_ONLY) for arg in args.kwonlyargs]
  if args.kwarg:
    result.append((args.kwarg.arg, inspect.Parameter.VAR_KEYWORD))
  return result


def base_class(node):
  if isinstance(node, ast.Subscript):
    node = node.value
  name = ast.unparse(node)
  # NamedTuple is a class factory; its instances derive from tuple.
  if name == 'NamedTuple':
    return tuple
  if name == 'types.ModuleType':
    return types.ModuleType
  return getattr(curry, name, None) or getattr(abc, name, None) or getattr(builtins, name)


class TestSurface(cytest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.stub = Path(curry.__file__).with_suffix('.pyi')
    cls.tree = ast.parse(cls.stub.read_text(encoding='utf-8'))
    cls.names = ast.literal_eval(next(node.value for node in cls.tree.body
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
        and target.id == '__all__' for target in node.targets)))

  def test_exports_and_documentation(self):
    self.assertIn('public', ast.get_docstring(self.tree))
    self.assertEqual(curry.__all__, self.names)
    self.assertEqual(len(self.names), len(set(self.names)))
    documented = set()
    for node in self.tree.body:
      if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        documented.add(node.name)
        if node.name in self.names:
          with self.subTest(name=node.name):
            self.assertTrue(ast.get_docstring(node))
      elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        documented.add(node.target.id)
    self.assertLessEqual(set(self.names), documented)
    for name in dir(curry):
      if not name.startswith('_'):
        with self.subTest(name=name):
          value = getattr(curry, name)
          self.assertTrue(name in self.names or isinstance(value, types.ModuleType)
              and value.__name__.startswith(curry.__name__ + '.'))
    for name in self.names:
      self.assertTrue(hasattr(curry, name), name)

  def check_function(self, node, value):
    # Older supported Pythons omit the text signature of this inherited
    # builtin.  Check its calling convention directly in that case.
    if value is types.ModuleType.__dir__ and not value.__text_signature__:
      self.assertEqual(parameters(node.args),
          [('self', inspect.Parameter.POSITIONAL_ONLY)])
      module = types.ModuleType('surface')
      self.assertIsInstance(value(module), list)
      for args, kwds in [((), {}), ((module, module), {}), ((), {'self': module})]:
        with self.assertRaises(TypeError):
          value(*args, **kwds)
      return
    self.assertEqual(parameters(node.args),
        [(p.name, p.kind) for p in inspect.signature(value).parameters.values()])

  def test_functions_and_methods(self):
    instances = {
        'Term': lambda: curry.term(1),
        'Data': lambda: curry.import_('Prelude').Just(1),
        'ConstructorClass': lambda: curry.import_('Prelude').Just(1),
        'Function': lambda: curry.eval(curry.import_('Prelude').id).one(),
        'Var': lambda: curry.free('x'),
        }
    for node in self.tree.body:
      if not isinstance(node, (ast.FunctionDef, ast.ClassDef)) or node.name not in self.names:
        continue
      if isinstance(node, ast.FunctionDef):
        with self.subTest(name=node.name):
          self.check_function(node, getattr(curry, node.name))
      else:
        cls = getattr(curry, node.name)
        properties = {method.name for method in node.body
            if isinstance(method, ast.FunctionDef) and any(
                isinstance(decorator, ast.Name) and decorator.id == 'property'
                for decorator in method.decorator_list)}
        setters = {decorator.value.id for method in node.body
            if isinstance(method, ast.FunctionDef)
            for decorator in method.decorator_list
            if isinstance(decorator, ast.Attribute) and decorator.attr == 'setter'
            and isinstance(decorator.value, ast.Name)}
        for method in node.body:
          if isinstance(method, ast.FunctionDef):
            with self.subTest(name=node.name, method=method.name):
              if method.name in properties:
                instance = instances[node.name]()
                getattr(instance, method.name)
                if method.name not in setters:
                  with self.assertRaises(AttributeError):
                    setattr(instance, method.name, object())
              else:
                self.check_function(method, getattr(cls, method.name))

  def test_class_bases(self):
    for node in self.tree.body:
      if isinstance(node, ast.ClassDef) and node.name in self.names:
        with self.subTest(name=node.name):
          cls = getattr(curry, node.name)
          self.assertTrue(inspect.isclass(cls))
          self.assertEqual(cls.__bases__, tuple(map(base_class, node.bases)) or (object,))

  def test_removed_options_are_rejected(self):
    for keyword in ('mode', 'exprtype'):
      with self.subTest(keyword=keyword), self.assertRaises(TypeError):
        curry.compile('x = 1', **{keyword: 'expr'})
    with self.assertRaises(TypeError):
      curry.eval(1, **{'converter': None})
    for flag in ('default' + 'converter', 'typed' + '_expr'):
      self.assertNotIn(flag, curry.flags)

  def test_session_signatures(self):
    for name in ('import_', 'compile', 'save', 'load', 'wait'):
      self.assertIn(name, self.names)
    self.assertEqual(list(inspect.signature(curry.wait).parameters), ['module'])
    self.assertEqual(list(inspect.signature(curry.reset).parameters), ['flags'])

  def test_experimental_definition_metadata(self):
    def annotations(name):
      declaration = next(node for node in self.tree.body
          if isinstance(node, ast.ClassDef) and node.name == name)
      return {node.target.id: ast.unparse(node.annotation)
              for node in declaration.body if isinstance(node, ast.AnnAssign)}
    info = curry.info(curry.import_('Prelude'))
    self.assertEqual(annotations('_ModuleInfo')['compilation'], 'CompilationInfo')
    self.assertEqual(annotations('_ModuleInfo')['definitions'], 'Mapping[str, Symbol]')
    self.assertIsInstance(info.compilation, curry.CompilationInfo)
    self.assertEqual(tuple(annotations('CompilationInfo')), curry.CompilationInfo._fields)
    self.assertIn('DefinitionUnavailableError', self.names)
    identity = info.definitions['Prelude.id']
    self.assertEqual(annotations('Symbol')['takes_dictionaries'], 'bool')
    self.assertIs(identity.takes_dictionaries, False)
    with self.assertRaises(AttributeError):
      identity.takes_dictionaries = True
    for item in (info.definitions['Prelude.id'], info.types['Bool']):
      fields = annotations(type(item).__name__)
      for name in ('closure_digest', 'definition_digest', 'references'):
        self.assertEqual(fields[name], 'tuple[str, ...]' if name == 'references' else 'str')
        self.assertIsInstance(getattr(item, name), tuple if name == 'references' else str)
        with self.assertRaises(AttributeError):
          setattr(item, name, None)

  def test_constructor_class_surface(self):
    for name in ('DataClass', 'ConstructorClass'):
      self.assertIn(name, self.names)
    self.assertEqual(curry.DataClass.__bases__, (curry.Data,))
    self.assertEqual(curry.ConstructorClass.__bases__, (curry.DataClass,))
    declaration = next(node for node in self.tree.body
        if isinstance(node, ast.ClassDef) and node.name == 'ConstructorClass')
    annotations = {node.target.id: ast.unparse(node.annotation)
        for node in declaration.body if isinstance(node, ast.AnnAssign)}
    module = curry.compile('data Box = Box Int\n', name='SurfaceMetadata450')
    value = module.Box(7)
    for name, cls in (('symbol', curry.Symbol), ('datatype', curry.DataType)):
      with self.subTest(name=name):
        self.assertEqual(annotations[name], 'ClassVar[%s]' % cls.__name__)
        metadata = getattr(module.Box, name)
        self.assertIsInstance(metadata, cls)
        self.assertIs(getattr(value, name), metadata)
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          setattr(value, name, metadata)
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          delattr(value, name)

  def test_stream_surface(self):
    self.assertIn('stream', self.names)
    self.assertIn('Stream', self.names)
    self.assertEqual(list(inspect.signature(curry.stream).parameters), ['action'])
    self.assertEqual(curry.Stream.__bases__, (abc.Iterator,))

  def test_tool_documentation(self):
    documentation = ast.get_docstring(self.tree)
    self.assertIn('sprite-exec', documentation)
    self.assertIn('IO ()', documentation)
    self.assertIn('Tool statuses', documentation)

  def test_internal_node_evaluation(self):
    from curry import backends
    self.assertIsInstance(cytest.raw.values(curry.term(1)).one(), backends.Node)
    self.assertEqual(curry.eval(curry.term(1)).one(), 1)


if __name__ == '__main__':
  unittest.main()
