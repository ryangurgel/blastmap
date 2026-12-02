# BlastMap

**AST Dependency Graph · PR Blast-Radius Analyzer · Context Slicer for Coding Agents**

Compare dois pontos do Git e descubra quais funções, módulos e rotas HTTP dependem do código alterado. Exporte um grafo navegável ou peça ao servidor MCP um recorte de código com orçamento de tokens.

![BlastMap mostrando o impacto de uma alteração em sete módulos e quatro rotas, seguido da tabela do benchmark](docs/blastmap-cover.png)

## Uso rápido

Requer Git, Python 3.11+ e uv. Execute a partir da pasta do BlastMap.

~~~powershell
uv sync --locked
uv run --locked blastmap --repo C:/caminho/do/repositorio index
uv run --locked blastmap --repo C:/caminho/do/repositorio impact --base origin/main --head HEAD
uv run --locked blastmap --repo C:/caminho/do/repositorio slice --base origin/main --head HEAD --budget 2500
uv run --locked blastmap --repo C:/caminho/do/repositorio view --base origin/main --head HEAD
~~~

O visualizador local imprime o endereço no terminal. Adicione `--output impact.html` ao comando `view` para gerar um HTML interativo autocontido. O relatório pode ser consultado por módulo ou símbolo e exportado como JSON.

- Omita `--head` para incluir a árvore de trabalho e arquivos novos que o Git não ignora.
- A base padrão é o ancestral comum das revisões. Use `--two-dot` para comparar diretamente as duas pontas.
- Use `--depth 2` para limitar o raio a dois saltos ou `index --output graph.json` para exportar o grafo completo de chamadas, imports e rotas.
- O exemplo em `docs/demo.html` usa um serviço de checkout de demonstração e é aberto diretamente no navegador.

## MCP

O servidor stdio fica vinculado ao repositório indicado no comando de inicialização. Exemplo de configuração para clientes que usam o objeto `mcpServers` no Windows.

~~~json
{
  "mcpServers": {
    "blastmap": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/blastmap", "run", "--locked", "blastmap", "--repo", "/absolute/path/to/repo", "mcp"]
    }
  }
}
~~~

| Ferramenta | Retorno |
| --- | --- |
| `index_repository` | Estatísticas do índice e contagem de chamadas sem destino ou ambíguas |
| `dependency_graph` | Vizinhança direta de um arquivo, incluindo chamadas e imports |
| `pr_blast_radius` | Alterações, dependentes, rotas e relação de cada aresta com base e head |
| `slice_pr_context` | JSON compacto com trechos, hunks, papéis e contagem de itens omitidos |

O recorte prioriza os pontos de mudança e os vizinhos estáticos. Para definições que ultrapassam a verba restante, tenta manter os hunks e depois os metadados de localização. O orçamento se aplica ao JSON compacto do conteúdo retornado pelo MCP, com `o200k_base`. Tags de mensagem e instruções do cliente ficam a cargo da aplicação que consome o servidor. Na primeira utilização, o tiktoken pode baixar os dados da codificação.

## Benchmark

| Repositório | Arquivos inteiros (tokens) | Recorte (tokens) | Redução | Evidências |
| --- | ---: | ---: | ---: | ---: |
| Flask 3.1.0 | 23.725 | 2.785 | 88,3% | 4/4 |
| Express 4.21.2 | 6.378 | 543 | 91,5% | 2/2 |
| Redux Toolkit v2.6.1 | 10.967 | 2.431 | 77,8% | 2/2 |
| chi v5.2.1 | 4.923 | 2.161 | 56,1% | 14/14 |
| **Total** | **45.993** | **7.920** | **82,8%** | **22/22** |

O script baixa revisões públicas fixadas em Git e aplica, em memória, uma alteração de espaço na primeira linha de uma definição por repositório. A referência manual consiste na definição editada e nos respectivos chamadores diretos listados em `scripts/benchmark.py`. A linha de base envia os arquivos completos que contêm essas evidências. O recorte recebe até 4.500 tokens por caso. A coluna de evidências mede a presença do código de cada definição na resposta. A métrica é cobertura dos trechos neste experimento controlado, com quatro casos.

~~~powershell
uv run --locked python scripts/benchmark.py --repos .blastmap/public-repos --output docs/benchmark.json
uv run --locked python scripts/demo.py .blastmap/checkout-demo --output docs/demo.html --benchmark docs/benchmark.json
uv run --locked python -m unittest discover -s tests -v
~~~

## Como a análise funciona

- O Tree-sitter extrai definições, referências, imports e chamadas em Python, JavaScript/JSX, TypeScript/TSX e Go. O SQLite reutiliza a extração por extensão, SHA-256 e versão do esquema.
- O motor associa os hunks às menores unidades que os contêm e percorre as arestas em sentido inverso. Analisa a base e o head para incluir dependentes que perderam o destino após a mudança.
- A resolução cobre imports locais Python, ESM, CommonJS e pacotes Go, incluindo alguns padrões de reexportação e receivers. As rotas são inferidas a partir de registros com caminhos literais e handlers estáticos, como decoradores Python e chamadas no estilo Express ou Go.
- O raio é uma estimativa estática. Reflexão, aliases configurados apenas no bundler, injeção de dependências, dispatch dinâmico e registros de rota montados em tempo de execução podem deixar arestas sem resolução. O relatório registra a quantidade de chamadas sem destino ou ambíguas e enumera erros de parsing e arquivos ignorados pelo indexador, como binários, symlinks e arquivos acima de 2 MB.
