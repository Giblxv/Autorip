# Digest do atualizador de releases

O atualizador do AutoRIP prepara uma nova versão somente quando o asset `AutoRIP_Setup.exe` da release possui um digest `sha256:<64 hex>` fornecido pela API do GitHub. Depois do download, o SHA-256 local precisa coincidir simultaneamente com o digest nativo do asset e com o arquivo `SHA256SUMS.txt` publicado na release.

Essa dupla verificação reduz o risco de aceitar um instalador alterado ou um manifesto inconsistente. Releases sem digest válido são ignoradas sem baixar o instalador, preservando o comportamento fail-safe do atualizador.

A API do GitHub expõe o digest calculado no upload do asset. O campo pode ser nulo em respostas antigas ou para assets sem digest; nesses casos o AutoRIP não prepara a atualização. O instalador continua sem ser executado automaticamente: ele só é iniciado depois de uma nova conferência do hash salvo no estado pendente.

Fontes consultadas:

- GitHub Changelog, “Releases now expose digests for release assets” (03/06/2025): https://blog.github.com/changelog/2025-06-03-releases-now-expose-digests-for-release-assets/
- GitHub REST API, “REST API endpoints for release assets”: https://docs.github.com/en/rest/releases/assets
- GitHub Docs, “Verifying the integrity of a release”: https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/secure-your-dependencies/verify-release-integrity
